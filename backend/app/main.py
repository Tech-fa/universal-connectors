from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from importlib.metadata import version as package_version
from pathlib import Path
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field
from starlette.requests import Request
from starlette.responses import Response

from app.api_keys import router as api_keys_router
from app.auth import auth_middleware, bootstrap_admin
from app.auth import router as auth_router
from app.auth.errors import ApiAuthError, api_auth_error_handler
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
from app.integrations.store import IntegrationSaveError, save_integration, test_saved_integration
from app.jobs import start_worker, stop_worker, worker_running
from app.security_headers import security_middleware
from app.settings import load_settings
from app.store.schemas import sync_resource_schemas

STATIC_DIR = Path(__file__).resolve().parent / "static"
INDEX_FILE = STATIC_DIR / "index.html"

RESERVED_PREFIXES = ("/api", "/docs", "/redoc")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = load_settings()
    configure_engine(settings.DATABASE_URL)
    upgrade_to_head()
    bootstrap_admin(settings)
    load_registry()
    sync_resource_schemas()
    mount_connector_routers(app)
    start_retention()
    start_worker()
    try:
        yield
    finally:
        stop_worker()
        dispose_engine()


app = FastAPI(title="Universal Connectors", lifespan=lifespan)
app.middleware("http")(auth_middleware)
app.middleware("http")(security_middleware)
app.add_middleware(CallLogMiddleware)  # last, so it is the outermost
app.add_exception_handler(ApiAuthError, api_auth_error_handler)  # type: ignore[arg-type]  # Starlette types exc as Exception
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
def list_connectors() -> dict[str, list[dict[str, Any]]]:
    return {"connectors": [catalogue_entry(connector) for connector in enabled_connectors()]}


@api_router.get("/connectors/{slug}", dependencies=[Depends(require_permission("read"))])
def connector_detail(slug: str) -> dict[str, Any]:
    connector = get_enabled(slug)
    if connector is None:
        raise HTTPException(status_code=404, detail="Not Found")
    return catalogue_entry(connector)


class IntegrationSaveRequest(BaseModel):
    connector_slug: str
    settings: dict[str, Any] = Field(default_factory=dict)


@api_router.post("/integrations", dependencies=[Depends(require_permission("manage"))])
def create_integration(body: IntegrationSaveRequest, request: Request) -> dict[str, Any]:
    check_new_integration(request, body.connector_slug)
    try:
        integration, result = save_integration(body.connector_slug, body.settings)
    except IntegrationSaveError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    request.state.integration_id = integration.id
    return {
        "id": str(integration.id),
        "connector_slug": integration.connector_slug,
        "settings": integration.settings,
        "last_test": result,
        "test": result,
    }


@api_router.post(
    "/integrations/{integration_id}/test",
    dependencies=[Depends(require_integration("manage"))],
)
def test_integration(integration_id: UUID) -> dict[str, Any]:
    try:
        return test_saved_integration(integration_id)
    except IntegrationSaveError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


app.include_router(api_router)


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
        raise HTTPException(
            status_code=503,
            detail="Frontend build is missing. Run npm run build in frontend/.",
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
async def connector_endpoint(slug: str, path: str = "") -> JSONResponse:
    return JSONResponse({"detail": "Not Found"}, status_code=404)


@app.get("/", include_in_schema=False)
async def spa_root() -> FileResponse:
    return spa_index()


@app.get("/{full_path:path}", include_in_schema=False)
async def spa_fallback(full_path: str, request: Request) -> Response:
    path = request.url.path
    if is_reserved_path(path):
        return JSONResponse({"detail": "Not Found"}, status_code=404)

    static_file = safe_static_file(full_path)
    if static_file is not None:
        return FileResponse(static_file)

    return spa_index()
