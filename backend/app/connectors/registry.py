"""Load connector packages, disable broken declarations, keep the rest."""

from __future__ import annotations

import importlib
import logging
from dataclasses import dataclass, field
from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel

from app.connectors.base import (
    ConnectorJob,
    OAuthConfig,
    ResourceType,
    Workflow,
    declaration_problems,
    export_form_schema,
    parse_oauth,
    parse_workflows,
)

logger = logging.getLogger(__name__)

# Add a connector by appending its package import path. Core code stays unchanged.
CONNECTORS: list[str] = [
    "app.connectors.gmail",
    "app.connectors.google_calendar",
    "app.connectors.quickbooks",
]


@dataclass
class LoadedConnector:
    slug: str
    name: str
    description: str
    icon: str
    form: type[BaseModel]
    form_schema: dict[str, Any]
    resource_types: list[ResourceType]
    router: APIRouter
    jobs: list[ConnectorJob]
    connection_test: Any
    module: str
    oauth: OAuthConfig | bool = False
    on_delete: Any = None
    on_pause: Any = None
    on_resume: Any = None
    start: Any = None
    stop: Any = None
    workflows: list[Workflow] = field(default_factory=list)



@dataclass
class DisabledConnector:
    slug: str
    module: str
    problems: list[str]


@dataclass
class Registry:
    enabled: dict[str, LoadedConnector] = field(default_factory=dict)
    disabled: list[DisabledConnector] = field(default_factory=list)
    started: bool = False


_registry = Registry()


def load_registry(modules: list[str] | None = None) -> Registry:
    """Import each connector, disable broken ones, and keep the process up."""

    global _registry
    selected = list(CONNECTORS if modules is None else modules)
    enabled: dict[str, LoadedConnector] = {}
    disabled: list[DisabledConnector] = []

    for module_path in selected:
        loaded, failure = _load_one(module_path)
        if loaded is not None and loaded.slug in enabled:
            failure = DisabledConnector(
                slug=loaded.slug,
                module=module_path,
                problems=[f"duplicate slug {loaded.slug}"],
            )
        if failure is not None:
            disabled.append(failure)
            logger.warning(
                "Disabled connector %s: %s",
                failure.slug,
                "; ".join(failure.problems),
            )
            continue
        assert loaded is not None
        enabled[loaded.slug] = loaded

    _registry = Registry(enabled=enabled, disabled=disabled, started=True)
    from app.jobs.connector_jobs import register_connector_jobs

    register_connector_jobs()
    return _registry


def enabled_connectors() -> list[LoadedConnector]:
    _ensure_loaded()
    return list(_registry.enabled.values())


def disabled_connectors() -> list[DisabledConnector]:
    _ensure_loaded()
    return list(_registry.disabled)


def get_enabled(slug: str) -> LoadedConnector | None:
    _ensure_loaded()
    return _registry.enabled.get(slug)


def catalogue_entry(connector: LoadedConnector) -> dict[str, Any]:
    schema = connector.form_schema
    if connector.oauth:
        from app.oauth import redirect_url

        schema = dict(connector.form_schema)
        hints = dict(schema.get("x-ui") or {})
        hints["redirect_url"] = redirect_url()
        schema["x-ui"] = hints
    return {
        "slug": connector.slug,
        "name": connector.name,
        "description": connector.description,
        "icon": connector.icon,
        "form_schema": schema,
        "resources": [item.name for item in connector.resource_types],
        "oauth": bool(connector.oauth),
    }


def _ensure_loaded() -> None:
    if not _registry.started:
        load_registry()


def _load_one(module_path: str) -> tuple[LoadedConnector | None, DisabledConnector | None]:
    fallback_slug = module_path.rsplit(".", 1)[-1]
    try:
        module = importlib.import_module(module_path)
    except Exception as exc:  # noqa: BLE001 - a bad connector must not stop startup
        return None, DisabledConnector(
            slug=fallback_slug,
            module=module_path,
            problems=[f"import failed: {exc}"],
        )

    try:
        problems = declaration_problems(module)
    except Exception as exc:  # noqa: BLE001 - a malformed value must not stop startup
        problems = [f"declaration is invalid: {exc}"]
    slug = getattr(module, "slug", None)
    recorded_slug = slug.strip() if isinstance(slug, str) and slug.strip() else fallback_slug
    if problems:
        return None, DisabledConnector(
            slug=recorded_slug,
            module=module_path,
            problems=problems,
        )

    form = module.form
    return (
        LoadedConnector(
            slug=module.slug,
            name=module.name,
            description=module.description,
            icon=module.icon,
            form=form,
            form_schema=export_form_schema(form),
            resource_types=list(module.resource_types),
            router=module.router,
            jobs=list(module.jobs),
            connection_test=module.connection_test,
            module=module_path,
            oauth=parse_oauth(getattr(module, "oauth", False)),
            on_delete=getattr(module, "on_delete", None),
            on_pause=getattr(module, "on_pause", None),
            on_resume=getattr(module, "on_resume", None),
            start=getattr(module, "start", None),
            stop=getattr(module, "stop", None),
            workflows=parse_workflows(getattr(module, "workflows", None)),

        ),
        None,
    )
