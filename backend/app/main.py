from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from importlib.metadata import version as package_version
from pathlib import Path
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, FastAPI
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Match

from app.api_keys import router as api_keys_router
from app.auth import auth_middleware, bootstrap_admin
from app.auth import router as auth_router
from app.auth.middleware import INTEGRATION_PATH
from app.auth.scopes import (
    check_new_integration,
    require_connector,
    require_integration,
    require_permission,
)
from app.call_log import CallLogMiddleware, start_retention
from app.call_log import router as call_log_router
from app.connectors.mount import mount_connector_routers
from app.connectors.registry import catalogue_entry, enabled_connectors, get_enabled, load_registry
from app.db import configure_engine, database_reachable, dispose_engine, upgrade_to_head
from app.errors import ApiError, ErrorBody, install_error_handlers
from app.idempotency import IdempotencyMiddleware, install_idempotency, require_idempotency
from app.idempotency import start_retention as start_idempotency_retention
from app.integrations.store import save_integration, test_saved_integration
from app.jobs import start_worker, stop_worker, worker_running
from app.logging import configure_logging, set_integration_id
from app.pagination import ListPage, PageParams, paginate_items
from app.request_id import RequestIdMiddleware
from app.security_headers import security_middleware
from app.settings import load_settings
from app.store.schemas import sync_resource_schemas

STATIC_DIR = Path(__file__).resolve().parent / "static"
INDEX_FILE = STATIC_DIR / "index.html"

RESERVED_PREFIXES = ("/api", "/docs", "/redoc")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = load_settings()
    configure_logging(settings.LOG_LEVEL)
    configure_engine(settings.DATABASE_URL)
    upgrade_to_head()
    configure_logging(settings.LOG_LEVEL)
    bootstrap_admin(settings)
    load_registry()
    sync_resource_schemas()
    mount_connector_routers(app)
    start_retention()
    start_idempotency_retention()
    start_worker()
    try:
        yield
    finally:
        stop_worker()
        dispose_engine()


app = FastAPI(
    title="Universal Connectors",
    lifespan=lifespan,
    responses={"default": {"model": ErrorBody, "description": "Any error"}},
)
app.add_middleware(IdempotencyMiddleware)
app.middleware("http")(auth_middleware)
app.middleware("http")(security_middleware)
# The last one added is the outermost.
app.add_middleware(CallLogMiddleware)
app.add_middleware(RequestIdMiddleware)
install_error_handlers(app)
install_idempotency(app)
api_router = APIRouter(prefix="/api")
api_router.include_router(auth_router)
api_router.include_router(api_keys_router)
api_router.include_router(call_log_router)


@api_router.get("/health")
def health() -> JSONResponse:
    reachable = database_reachable()
    payload = {
        "status": "ok" if reachable else "error",
        "version": package_version("universal-connectors"),
        "database": reachable,
        "worker": worker_running(),
    }
    return JSONResponse(payload, status_code=200 if reachable else 503)


@api_router.get("/connectors", dependencies=[Depends(require_permission("read"))])
def list_connectors(page: PageParams) -> ListPage:
    """Return the enabled connectors by name."""

    return paginate_items(
        enabled_connectors(),
        page,
        key=lambda connector: (connector.name, connector.slug),
        serialize=catalogue_entry,
    )


@api_router.get("/connectors/{slug}", dependencies=[Depends(require_permission("read"))])
def connector_detail(slug: str) -> dict[str, Any]:
    connector = get_enabled(slug)
    if connector is None:
        raise ApiError("connector_not_found")
    return catalogue_entry(connector)


class IntegrationSaveRequest(BaseModel):
    connector_slug: str
    settings: dict[str, Any] = Field(default_factory=dict)


@api_router.post(
    "/integrations",
    dependencies=[Depends(require_permission("manage")), Depends(require_idempotency)],
)
def create_integration(body: IntegrationSaveRequest, request: Request) -> dict[str, Any]:
    check_new_integration(request, body.connector_slug)
    integration, result = save_integration(body.connector_slug, body.settings)
    request.state.integration_id = integration.id
    set_integration_id(str(integration.id))
    return {
        "id": str(integration.id),
        "connector_slug": integration.connector_slug,
        "settings": integration.settings,
        "last_test": result,
        "test": result,
    }


@api_router.post(
    "/integrations/{integration_id}/test",
    dependencies=[Depends(require_integration("manage")), Depends(require_idempotency)],
)
def test_integration(integration_id: UUID) -> dict[str, Any]:
    set_integration_id(str(integration_id))
    return test_saved_integration(integration_id)


app.include_router(api_router)


@app.api_route(
    "/api/{path:path}",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"],
    include_in_schema=False,
)
async def unknown_api_path(path: str, request: Request) -> None:
    """Answer 405 when the path exists with another method, otherwise 404.

    Without this route, a POST to an unknown path would match only the GET route of the Vue app
    and be answered with 405.
    """

    for route in app.router.routes:
        if getattr(route, "name", None) == "spa_fallback":
            continue
        if route.matches(request.scope)[0] is Match.PARTIAL:
            raise ApiError("method_not_allowed")
    raise ApiError("not_found")


def is_reserved_path(path: str) -> bool:
    if path == "/openapi.json" or path.startswith("/openapi.json/"):
        return True
    for prefix in RESERVED_PREFIXES:
        if path == prefix or path.startswith(prefix + "/"):
            return True
    return INTEGRATION_PATH.match(path) is not None


def safe_static_file(relative_path: str) -> Path | None:
    if not relative_path or relative_path.endswith("/"):
        return None
    candidate = (STATIC_DIR / relative_path).resolve()
    try:
        candidate.relative_to(STATIC_DIR.resolve())
    except ValueError:
        return None
    if candidate.is_file():
        return candidate
    return None


def spa_index() -> FileResponse:
    if not INDEX_FILE.is_file():
        raise ApiError(
            "service_unavailable", "Frontend build is missing.", hint="Run npm run build in frontend/."
        )
    return FileResponse(INDEX_FILE, media_type="text/html")


@app.api_route(
    "/{slug}-integration",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"],
    include_in_schema=False,
    dependencies=[Depends(require_connector)],
)
@app.api_route(
    "/{slug}-integration/{path:path}",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"],
    include_in_schema=False,
    dependencies=[Depends(require_connector)],
)
async def connector_endpoint(slug: str, path: str = "") -> None:
    raise ApiError("not_found")


@app.get("/", include_in_schema=False)
async def spa_root() -> FileResponse:
    return spa_index()


@app.get("/{full_path:path}", include_in_schema=False)
async def spa_fallback(full_path: str, request: Request) -> Response:
    path = request.url.path
    if is_reserved_path(path):
        raise ApiError("not_found")

    static_file = safe_static_file(full_path)
    if static_file is not None:
        return FileResponse(static_file)

    return spa_index()
