from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from importlib.metadata import version as package_version
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, FastAPI, Query
from fastapi import Path as FastAPIPath
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from pydantic import BaseModel, Field
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Match

from app.agent_guide import install_agent_guide
from app.alerts.routes import router as alerts_router
from app.api_keys import router as api_keys_router
from app.auth import auth_middleware, bootstrap_admin
from app.auth import router as auth_router
from app.auth.middleware import INTEGRATION_PATH
from app.auth.scopes import require_connector, require_permission
from app.call_log import CallLogMiddleware, start_retention
from app.call_log import router as call_log_router
from app.connectors.mount import mount_connector_routers
from app.connectors.registry import catalogue_entry, enabled_connectors, get_enabled, load_registry
from app.db import configure_engine, database_reachable, dispose_engine, upgrade_to_head
from app.endpoint_docs import endpoint_docs
from app.errors import ApiError, ErrorBody, install_error_handlers
from app.first_run import router as first_run_router
from app.idempotency import IdempotencyMiddleware, install_idempotency
from app.idempotency import start_retention as start_idempotency_retention
from app.integrations import delete as _integration_delete  # noqa: F401  # registers the delete job
from app.integrations.routes import router as integrations_router
from app.jobs import start_worker, stop_worker, worker_running
from app.jobs.retention import start_retention as start_jobs_retention
from app.logging import configure_logging
from app.mcp_server import install_mcp, running_mcp
from app.oauth import CONNECTED_PAGE
from app.openapi import install_api_docs
from app.openapi_integration import install_integration_docs
from app.pagination import ListPage, PageOf, PageParams, paginate_items
from app.people import router as people_router
from app.request_id import RequestIdMiddleware
from app.security_headers import security_middleware
from app.settings import load_settings
from app.store.management import router as records_management_router
from app.store.schemas import sync_resource_schemas
from app.webhooks.routes import router as webhooks_router

STATIC_DIR = Path(__file__).resolve().parent / "static"
INDEX_FILE = STATIC_DIR / "index.html"

# Programs look under /.well-known for sign-in data. A web page there would mislead them.
RESERVED_PREFIXES = ("/api", "/docs", "/redoc", "/mcp", "/.well-known")


def _start_connectors() -> None:
    for connector in enabled_connectors():
        hook = connector.start
        if callable(hook):
            hook()


def _stop_connectors() -> None:
    for connector in enabled_connectors():
        hook = connector.stop
        if callable(hook):
            hook()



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
    start_jobs_retention()
    start_worker()
    _start_connectors()
    try:
        async with running_mcp(app):
            yield
    finally:
        _stop_connectors()
        stop_worker()
        dispose_engine()



app = FastAPI(
    title="Universal Connectors",
    lifespan=lifespan,
    docs_url=None,  # install_api_docs serves both pages without a CDN
    redoc_url=None,
    responses={"default": {"model": ErrorBody, "description": "Any error"}},
)
install_api_docs(app)
install_integration_docs(app)
install_agent_guide(app)
install_mcp(app)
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
api_router.include_router(people_router)
api_router.include_router(api_keys_router)
api_router.include_router(call_log_router)
api_router.include_router(integrations_router)
api_router.include_router(records_management_router)
api_router.include_router(first_run_router)
api_router.include_router(alerts_router)
api_router.include_router(webhooks_router)


class HealthOut(BaseModel):
    status: Literal["ok", "error"] = Field(description="`ok` when the database answers.", examples=["ok"])
    version: str = Field(description="The installed version.", examples=["0.1.0"])
    database: bool = Field(description="True when the database answers.", examples=[True])
    worker: bool = Field(description="True when background jobs, such as syncs, are being run.", examples=[True])


class ConnectorOut(BaseModel):
    slug: str = Field(
        description="The id of the connector: `connector_slug` of an integration, and the start of its paths,"
        " `/{slug}-integration/`.",
        examples=["mailbox"],
    )
    name: str = Field(description="The name to show to a person.", examples=["Mailbox"])
    description: str = Field(description="What the connector connects to.", examples=["A made-up mail provider."])
    icon: str = Field(description="The name of the icon in the web app.", examples=["mailbox"])
    form_schema: dict[str, Any] = Field(
        description="JSON Schema of the `settings` object of an integration. `required` lists what must be sent."
        " `x-ui` of a field has its label, help, type and options, and `secret` when the value is a secret."
        " `x-ui.redirect_url` of an OAuth connector is the address to register at the provider.",
        examples=[
            {
                "type": "object",
                "required": ["api_token"],
                "properties": {
                    "api_token": {
                        "type": "string",
                        "title": "API token",
                        "description": "A token from the provider.",
                        "x-ui": {
                            "label": "API token",
                            "help": "A token from the provider.",
                            "type": "secret",
                            "required": True,
                            "secret": True,
                        },
                    }
                },
            }
        ],
    )
    resources: list[str] = Field(
        description="The kinds of record it stores: a `resource` of a sync and of the record endpoints.",
        examples=[["message"]],
    )
    oauth: bool = Field(
        description="True when a person must allow access with"
        " `POST /api/integrations/{integration_id}/connect`.",
        examples=[False],
    )


@api_router.get(
    "/oauth/callback",
    response_class=HTMLResponse,
    tags=["System"],
    **endpoint_docs(
        summary="Finish an account connection",
        what="The address the provider sends the browser back to after a person allowed or refused access. It"
        " stores the access token, tests the connection and answers with a small web page.",
        when="Do not call it yourself. Call `POST /api/integrations/{integration_id}/connect` and open the"
        " `authorization_url` it returns in a browser. The provider then calls this address.",
        side_effects="Uses up the `state`, asks the provider for tokens, stores them encrypted, and moves the"
        " integration to `active` or `error`. The page says `Connected` or `Could not connect`; both are 200.",
        errors={"invalid_request": "`state` is missing, changed, expired, used before, or belongs to another user."},
        response_description="A web page that says whether the account was connected.",
        response_example=CONNECTED_PAGE,
    ),
)
def oauth_callback(
    request: Request,
    state: Annotated[
        str | None,
        Query(
            description="The signed value from the authorization URL. It works once, for 10 minutes. Required.",
            examples=["made-up-nonce.made-up-signature"],
        ),
    ] = None,
    code: Annotated[
        str | None,
        Query(description="The code from the provider. Left out when access was refused.", examples=["made-up-code"]),
    ] = None,
    error: Annotated[
        str | None,
        Query(description="The reason from the provider when access was refused.", examples=["access_denied"]),
    ] = None,
) -> HTMLResponse:
    from app.auth.service import load_session
    from app.oauth import finish_callback

    auth_session = load_session(request)
    page = finish_callback(
        user_id=None if auth_session is None else auth_session.user_id,
        state=state,
        code=code,
        error=error,
    )
    return HTMLResponse(page)


HEALTH_DOCS = endpoint_docs(
    summary="Check the health",
    what="Says whether this install works: the database, the job worker and the version.",
    when="Use it to monitor the install, or to find out why other calls fail.",
    side_effects="None. It only reads.",
    response=HealthOut,
    response_description="The database answers.",
)
HEALTH_DOCS["responses"][503] = {
    "model": HealthOut,
    "description": "The database does not answer. The body has the usual fields and is not an error body.",
    "content": {
        "application/json": {
            "examples": {
                "database_down": {
                    "summary": "The database is down",
                    "value": {"status": "error", "version": "0.1.0", "database": False, "worker": True},
                }
            }
        }
    },
}


@api_router.get("/health", tags=["System"], **HEALTH_DOCS)
def health() -> JSONResponse:
    reachable = database_reachable()
    payload = {
        "status": "ok" if reachable else "error",
        "version": package_version("universal-connectors"),
        "database": reachable,
        "worker": worker_running(),
    }
    return JSONResponse(payload, status_code=200 if reachable else 503)


@api_router.get(
    "/connectors",
    dependencies=[Depends(require_permission("read"))],
    tags=["Connectors"],
    **endpoint_docs(
        summary="List connectors",
        what="Returns the connectors of this install by name, each with the form that an integration must fill in.",
        when="Use it first, to see what can be connected and which `settings` to send to `POST /api/integrations`.",
        side_effects="None. It only reads.",
        response=PageOf[ConnectorOut],
    ),
)
def list_connectors(page: PageParams) -> ListPage:
    """Return the enabled connectors by name."""

    return paginate_items(
        enabled_connectors(),
        page,
        key=lambda connector: (connector.name, connector.slug),
        serialize=catalogue_entry,
    )


@api_router.get(
    "/connectors/{slug}",
    dependencies=[Depends(require_permission("read"))],
    tags=["Connectors"],
    **endpoint_docs(
        summary="Read one connector",
        what="Returns one connector with the form that an integration must fill in.",
        when="Use it when you know the slug and need to know which `settings` the connector takes.",
        side_effects="None. It only reads.",
        errors={"connector_not_found": "No enabled connector has this slug."},
        response=ConnectorOut,
    ),
)
def connector_detail(
    slug: Annotated[
        str, FastAPIPath(description="The `slug` of the connector, from `GET /api/connectors`.", examples=["mailbox"])
    ],
) -> dict[str, Any]:
    connector = get_enabled(slug)
    if connector is None:
        raise ApiError("connector_not_found")
    return catalogue_entry(connector)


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
    if path == "/llms.txt" or path.startswith("/llms.txt/"):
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
