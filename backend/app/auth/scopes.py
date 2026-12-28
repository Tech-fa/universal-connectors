"""Check what an authenticated caller may do.

``auth_middleware`` authenticates the request. The checks here run in the routes, because only a
route knows its permission and integration. A web session may do everything; an API key is limited
to its scopes. Permissions do not include each other: a key with only ``manage`` cannot read.

A missing scope is named ``read``, ``write``, ``manage``, ``integration:<id>``,
``connector:<slug>`` or ``integrations:all``.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import Path
from starlette.requests import Request

from app.api_keys.models import ApiKey
from app.auth.errors import invalid_api_key, scope_missing
from app.db import get_session_factory
from app.integrations.models import Integration

Permission = Literal["read", "write", "manage"]
Reach = Literal["any", "integration", "all"]
READ_METHODS = {"GET", "HEAD", "OPTIONS"}
SCOPE_RULE = "scope_rule"

IntegrationId = Annotated[
    UUID,
    Path(
        description="The `id` of the integration, from `GET /api/integrations`.",
        examples=["7c9e6679-7425-40de-944b-e07fc1f90ae7"],
    ),
]


@dataclass(frozen=True)
class ScopeRule:
    """What a route dependency checks. The API description reads it from the dependency."""

    read: Permission
    write: Permission
    reach: Reach = "any"

    def permission(self, method: str) -> Permission:
        return self.read if method in READ_METHODS else self.write


def declare_scope[F: Callable[..., Any]](dependency: F, rule: ScopeRule) -> F:
    setattr(dependency, SCOPE_RULE, rule)
    return dependency


def scope_rule_of(dependency: Callable[..., Any]) -> ScopeRule | None:
    rule: ScopeRule | None = getattr(dependency, SCOPE_RULE, None)
    return rule


def current_api_key(request: Request) -> ApiKey | None:
    """Return the caller's key, or None for a web session. Raise 401 for neither."""

    api_key = getattr(request.state, "api_key", None)
    if api_key is None and getattr(request.state, "auth_session", None) is None:
        raise invalid_api_key()
    return api_key


def current_user_id(request: Request) -> UUID:
    api_key = current_api_key(request)
    return api_key.user_id if api_key is not None else request.state.auth_session.user_id


def check_permission(request: Request, permission: str) -> None:
    api_key = current_api_key(request)
    if api_key is not None and permission not in api_key.scopes["permissions"]:
        raise scope_missing(permission)


def check_all_integrations(request: Request) -> None:
    """For calls that are not about one integration and would reach past a limited key."""

    api_key = current_api_key(request)
    if api_key is not None and api_key.scopes["integrations"] != "all":
        raise scope_missing("integrations:all")


def check_new_integration(request: Request, connector_slug: str) -> None:
    """A new integration has no id yet, so a key limited to ids cannot create one."""

    api_key = current_api_key(request)
    if api_key is not None and api_key.scopes["integrations"] not in ("all", connector_slug):
        raise scope_missing(f"connector:{connector_slug}")


def check_integration(request: Request, integration_id: UUID) -> None:
    """Check that the caller reaches a saved integration.

    An id that does not exist passes for keys that are not limited to ids; the route answers 404.
    """

    api_key = current_api_key(request)
    if api_key is None:
        return
    reach = api_key.scopes["integrations"]
    if reach == "all":
        return
    if isinstance(reach, list):
        allowed = str(integration_id) in {item.lower() for item in reach}
    else:
        with get_session_factory()() as db:
            integration = db.get(Integration, integration_id)
        allowed = integration is None or integration.connector_slug == reach
    if not allowed:
        raise scope_missing(f"integration:{integration_id}")


def require_permission(permission: Permission) -> Callable[[Request], None]:
    """Route dependency for calls that are not about one integration."""

    def dependency(request: Request) -> None:
        check_permission(request, permission)

    return declare_scope(dependency, ScopeRule(permission, permission))


def require_all_integrations(
    permission: Permission, *, write: Permission | None = None
) -> Callable[[Request], None]:
    """Route dependency for calls about the whole account. ``write`` is for methods that change something."""

    rule = ScopeRule(permission, write or permission, "all")

    def dependency(request: Request) -> None:
        check_permission(request, rule.permission(request.method))
        check_all_integrations(request)

    return declare_scope(dependency, rule)


def require_integration(permission: Permission) -> Callable[[Request, UUID], None]:
    """Route dependency for paths with ``{integration_id}``: permission first, then reach."""

    def dependency(request: Request, integration_id: IntegrationId) -> None:
        check_permission(request, permission)
        check_integration(request, integration_id)

    return declare_scope(dependency, ScopeRule(permission, permission, "integration"))


CONNECTOR_SCOPE = ScopeRule("read", "write", "integration")


def require_connector(request: Request, slug: str) -> None:
    """Route dependency for ``/{slug}-integration`` paths: permission by method, then the slug.

    A key limited to ids passes here; ``require_integration`` checks the id where a route has one.
    """

    check_permission(request, CONNECTOR_SCOPE.permission(request.method))
    api_key = current_api_key(request)
    if api_key is None:
        return
    reach = api_key.scopes["integrations"]
    if isinstance(reach, str) and reach not in ("all", slug):
        raise scope_missing(f"connector:{slug}")
