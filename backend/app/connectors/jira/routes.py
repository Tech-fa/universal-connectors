"""Jira read endpoints: projects, issues, comments and sprints. No endpoint changes Jira."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Path, Query, Request
from pydantic import BaseModel, Field, create_model
from starlette.datastructures import QueryParams

from app.kit import (
    PageOf,
    PageParams,
    endpoint_docs,
    get_connector_integration,
    get_connector_settings,
    store,
)
from app.kit.errors import ApiError

from .client import JiraClient
from .parse import Fields, email_key, parse_issue, read_moment
from .resources import (
    COMMENT,
    COMMENT_PROPERTIES,
    CUSTOM_FIELD_PROPERTIES,
    ISSUE,
    ISSUE_PROPERTIES,
    LINK_PROPERTIES,
    PROJECT,
    PROJECT_PROPERTIES,
    RESOURCE_TYPES,
    SLUG,
    SPRINT,
    SPRINT_PROPERTIES,
)
from .stored import stored_ids, stored_records

router = APIRouter()

# One filter: the query parameter, the stored field it compares, and the value that was sent.
Wanted = tuple[str, str, Any]

UNASSIGNED = "unassigned"
FRESHNESS = (
    "The answer is as fresh as the last sync, which runs every 15 minutes. Start one sooner with"
    " `POST /api/integrations/{id}/sync`."
)
NO_WRITES = "None. It only reads what is stored here."
JIRA_ERRORS = {
    "rate_limited": "Jira asked to wait.",
    "service_unavailable": "Jira did not answer.",
    "integration_disconnected": "Jira rejected the API token: it was revoked or it expired.",
    "provider_scope_missing": "The token misses a scope, or its owner may not see this in Jira.",
}


def _model(name: str, properties: dict[str, Any], **special: Any) -> type[BaseModel]:
    """An answer model from the resource declaration, so the two always agree."""

    types: dict[str, Any] = {"string": str, "array": list[str]}
    fields: dict[str, Any] = {}
    for key, item in properties.items():
        kind = item["type"]
        declared = types[kind[0]] | None if isinstance(kind, list) else types[kind]
        fields[key] = (special.get(key, declared), Field(description=item["description"], examples=item["examples"]))
    return create_model(name, **fields)


JiraLinkOut = _model("JiraLinkOut", LINK_PROPERTIES)
JiraCustomFieldOut = _model("JiraCustomFieldOut", CUSTOM_FIELD_PROPERTIES)
_Links: Any = list[JiraLinkOut]  # type: ignore[valid-type]
_CustomFields: Any = list[JiraCustomFieldOut]  # type: ignore[valid-type]
JiraProjectOut = _model("JiraProjectOut", PROJECT_PROPERTIES)
JiraIssueOut = _model("JiraIssueOut", ISSUE_PROPERTIES, links=_Links, customFields=_CustomFields)
JiraCommentOut = _model("JiraCommentOut", COMMENT_PROPERTIES)
JiraSprintOut = _model("JiraSprintOut", SPRINT_PROPERTIES)

IssueRef = Annotated[
    str,
    Path(
        pattern=r"^([0-9]{1,20}|[A-Za-z][A-Za-z0-9_]*-[0-9]{1,20})$",
        description="The key or the id of the issue.",
        examples=["WEB-12"],
    ),
]
RecordId = Annotated[
    str,
    Path(pattern=r"^[0-9]{1,20}$", description="The Jira id: `id` of an item in the list.", examples=["10000"]),
]
ProjectFilter = Annotated[str | None, Query(description="Keep one project: its key or id.", examples=["WEB"])]
TextQuery = Annotated[str | None, Query(description="Search for these whole words. See above.", examples=["certificate"])]


def _list_docs(*, summary: str, what: str, when: str, response: Any, bad: str, not_found: str = "") -> dict[str, Any]:
    return endpoint_docs(
        summary=summary,
        what=what,
        when=f"{when} {FRESHNESS}",
        side_effects=NO_WRITES,
        errors={
            "invalid_limit": "limit is not from 1 to 500.",
            "invalid_cursor": "cursor is not one that this list returned.",
            "invalid_request": f"A parameter is unknown, {bad}",
            "not_found": not_found or "The resource is not available.",
        },
        response=PageOf[response],
    )


def _one_docs(*, thing: str, response: type[BaseModel]) -> dict[str, Any]:
    return endpoint_docs(
        summary=f"Read one {thing}",
        what=f"Returns one stored {thing}.",
        when=f"Use it with an id from a list or from an issue. {FRESHNESS}",
        side_effects=NO_WRITES,
        errors={"not_found": f"No {thing} with this id is stored."},
        response=response,
    )


@router.get(
    "/projects",
    **_list_docs(
        summary="List projects",
        what="Returns the stored projects by key. `q` searches the key and the name.",
        when="Use it to find the key of a project.",
        response=JiraProjectOut,
        bad="or `q` is empty.",
    ),
)
def list_projects(request: Request, page: PageParams, q: TextQuery = None) -> dict[str, Any]:
    return _list(request, page, PROJECT, ("q", "q", q), sort="key")


@router.get("/projects/{record_id}", **_one_docs(thing="project", response=JiraProjectOut))
def read_project(request: Request, record_id: RecordId) -> dict[str, Any]:
    return _stored(request, PROJECT, record_id)


@router.get(
    "/issues",
    **_list_docs(
        summary="List issues",
        what="Returns stored issues, the last changed first unless you send `sort`. `q` searches the key, the title"
        " and the description. Custom fields have the names that Jira shows.",
        when="Use it to see what is planned, blocked or done. `status_category` works across projects that name"
        " their statuses differently. `links` tells what blocks an issue.",
        response=JiraIssueOut,
        bad="a time is not valid, several sprints have the name in `sprint`, or `q` is empty.",
        not_found="No stored project or sprint has the value of `project` or `sprint`.",
    ),
)
def list_issues(
    request: Request,
    page: PageParams,
    project: ProjectFilter = None,
    status: Annotated[
        str | None, Query(description="Keep issues with this status, as Jira shows it.", examples=["In Progress"])
    ] = None,
    status_category: Annotated[
        Literal["todo", "in_progress", "done"] | None,
        Query(description="Keep issues whose status counts as this in Jira.", examples=["in_progress"]),
    ] = None,
    type: Annotated[  # noqa: A002
        str | None, Query(description="Keep issues of this type, as Jira shows it.", examples=["Bug"])
    ] = None,
    assignee: Annotated[
        str | None,
        Query(
            description="Keep the issues of one person: the email address, the account id or the exact name. An email"
            f" address finds nothing when the person hides it in Jira. Send {UNASSIGNED} for issues of nobody.",
            examples=["Ana Ruiz"],
        ),
    ] = None,
    sprint: Annotated[
        str | None,
        Query(
            description="Keep issues that are or were in this sprint: the id or the exact name.",
            examples=["Sprint 12"],
        ),
    ] = None,
    label: Annotated[str | None, Query(description="Keep issues with this label.", examples=["security"])] = None,
    parent: Annotated[
        str | None, Query(description="Keep the issues under this epic or other parent: its key.", examples=["WEB-1"])
    ] = None,
    updated_after: Annotated[
        str | None,
        Query(
            description="Keep issues that changed at this time or later: ISO 8601 with an offset.",
            examples=["2026-01-05T00:00:00Z"],
        ),
    ] = None,
    updated_before: Annotated[
        str | None,
        Query(
            description="Keep issues that last changed before this time: ISO 8601 with an offset.",
            examples=["2026-01-12T00:00:00Z"],
        ),
    ] = None,
    q: TextQuery = None,
    sort: Annotated[
        Literal["-updated", "updated", "-created", "created"],
        Query(description="By last change or by creation. A minus puts the latest first.", examples=["-updated"]),
    ] = "-updated",
) -> dict[str, Any]:
    _refuse_nul(request)
    listed = _list(
        request,
        page,
        ISSUE,
        ("project", "projectId", _project_id(request, project)),
        ("status", "status", status),
        ("status_category", "statusCategory", status_category),
        ("type", "type", type),
        ("assignee", *_assignee(assignee)),
        ("sprint", "sprintIds[contains]", _sprint_id(request, sprint)),
        ("label", "labels[contains]", label),
        ("parent", *_parent(request, parent)),
        ("updated_after", "updatedAt[gte]", _moment("updated_after", updated_after)),
        ("updated_before", "updatedAt[lt]", _moment("updated_before", updated_before)),
        ("q", "q", q),
        ("sort", "sort", f"{sort}At"),
    )
    _refresh_related(request, listed["items"])
    return listed


@router.get(
    "/issues/{issue}",
    **endpoint_docs(
        summary="Read one issue",
        what="Returns one stored issue by its key or id. `live=true` reads a stored one again from Jira. An issue that"
        " moved has a new key, but keeps its id.",
        when=f"Use the store by default. Send `live=true` when the stored copy may be out of date. {FRESHNESS}",
        side_effects="None. A live read calls Jira and does not write the store.",
        errors={
            "not_found": "No issue with this key or id is stored, or on a live read this integration can no longer"
            " reach it.",
            "invalid_request": "On a live read, Jira refused the call.",
            "invalid_cursor": "A page cursor was not valid while the stored issues were read.",
            **JIRA_ERRORS,
        },
        response=JiraIssueOut,
    ),
)
def read_issue(
    request: Request,
    issue: IssueRef,
    live: Annotated[
        bool, Query(description="When true, read it from Jira instead of the store.", examples=[False])
    ] = False,
) -> dict[str, Any]:
    stored = _stored_issue(request, issue)
    if not live:
        _refresh_related(request, [stored])
        return stored
    client = JiraClient(get_connector_settings(request))
    found = parse_issue(client.issue(stored["id"]), Fields(client.fields()), site=client.site)
    if not _is_stored(request, PROJECT, found["projectId"]):
        # It moved to a project that the form leaves out.
        raise ApiError("not_found", f"Issue {issue} moved to a project that is not synced.")
    _refresh_related(request, [found])
    return found


@router.get(
    "/comments",
    **_list_docs(
        summary="List comments",
        what="Returns stored comments, the oldest first unless you send `sort`. `q` searches the text. Comments that"
        " only a role or group may see are included when the account of the token sees them, and name it in"
        " `restrictedTo`.",
        when="Send `issue` to read the discussion of one issue.",
        response=JiraCommentOut,
        bad="or `q` is empty.",
        not_found="No stored issue or project has the value of `issue` or `project`.",
    ),
)
def list_comments(
    request: Request,
    page: PageParams,
    issue: Annotated[
        str | None, Query(description="Keep the comments of this issue: its key or id.", examples=["WEB-12"])
    ] = None,
    project: ProjectFilter = None,
    author: Annotated[
        str | None,
        Query(description="Keep the comments of this account id.", examples=["5b10ac8d82e05b22cc7d4ef6"]),
    ] = None,
    q: TextQuery = None,
    sort: Annotated[
        Literal["created", "-created"], Query(description="created, or -created for the latest first.", examples=["-created"])
    ] = "created",
) -> dict[str, Any]:
    _refuse_nul(request)
    return _list(
        request,
        page,
        COMMENT,
        ("issue", "issueId", None if issue is None else _stored_issue(request, issue)["id"]),
        ("project", "projectId", _project_id(request, project)),
        ("author", "authorId", author),
        ("q", "q", q),
        ("sort", "sort", f"{sort}At"),
    )


@router.get("/comments/{record_id}", **_one_docs(thing="comment", response=JiraCommentOut))
def read_comment(request: Request, record_id: RecordId) -> dict[str, Any]:
    return _stored(request, COMMENT, record_id)


@router.get(
    "/sprints",
    **_list_docs(
        summary="List sprints",
        what="Returns stored sprints by name. `q` searches the name and the goal. A project without sprints has none.",
        when="Send `state=active` to find the sprint that runs now, then list the issues with its id in `sprint`.",
        response=JiraSprintOut,
        bad="or `q` is empty.",
    ),
)
def list_sprints(
    request: Request,
    page: PageParams,
    state: Annotated[
        Literal["future", "active", "closed"] | None, Query(description="Keep sprints in this state.", examples=["active"])
    ] = None,
    board: Annotated[str | None, Query(description="Keep the sprints of this board: its id.", examples=["5"])] = None,
    q: TextQuery = None,
) -> dict[str, Any]:
    return _list(request, page, SPRINT, ("state", "state", state), ("board", "boardId", board), ("q", "q", q), sort="name")


@router.get("/sprints/{record_id}", **_one_docs(thing="sprint", response=JiraSprintOut))
def read_sprint(request: Request, record_id: RecordId) -> dict[str, Any]:
    return _stored(request, SPRINT, record_id)


def _list(request: Request, page: Any, resource: str, *wanted: Wanted, sort: str = "") -> dict[str, Any]:
    _refuse_unknown(request, {name for name, _field, _value in wanted})
    _refuse_nul(request)
    params = [(field, str(value)) for _name, field, value in wanted if value is not None]
    if sort:
        params.append(("sort", sort))
    declared = next(item for item in RESOURCE_TYPES if item.name == resource)
    query = store.parse_record_query(QueryParams(params), declared)
    listed = store.list_records(get_connector_integration(request).id, SLUG, resource, query, page)
    return {"items": [item["data"] for item in listed["items"]], "next_cursor": listed["next_cursor"]}


def _stored(request: Request, resource: str, record_id: str) -> dict[str, Any]:
    try:
        record = store.get_record(get_connector_integration(request).id, SLUG, resource, record_id)
    except ApiError as exc:
        if exc.code != "not_found":
            raise
        raise _not_stored(resource.partition(".")[2], record_id) from exc
    data: dict[str, Any] = record["data"]
    return data


def _is_stored(request: Request, resource: str, record_id: str) -> bool:
    """False for a record that was deleted, which ``store.get`` would still return."""

    try:
        _stored(request, resource, record_id)
    except ApiError as exc:
        if exc.code != "not_found":
            raise
        return False
    return True


def _refresh_related(request: Request, issues: list[dict[str, Any]]) -> None:
    """Show linked issues and parents as they are stored now.

    Jira does not count a change of one issue as a change of those that link to it, so the copies in them get old.
    """

    ids = {link["id"] for issue in issues for link in issue["links"]} | {issue["parentId"] for issue in issues}
    ids.discard("")
    if not ids:
        return
    these = store.Filter("id", "in", ",".join(sorted(ids)))
    now = {item["external_id"]: item["data"] for item in stored_records(get_connector_integration(request).id, ISSUE, these)}
    for issue in issues:
        if issue["parentId"] in now:
            issue["parentKey"] = now[issue["parentId"]]["key"]
        for link in issue["links"]:
            if link["id"] in now:
                link.update({name: now[link["id"]][name] for name in ("key", "summary", "status")})


def _parent(request: Request, wanted: str | None) -> tuple[str, str | None]:
    """Compare the id of the parent, which stays the same when its key changes."""

    if wanted is None:
        return "parentKey", None
    key = wanted.strip().upper()
    found = stored_ids(get_connector_integration(request).id, ISSUE, store.Filter("key", "eq", key))
    return ("parentId", min(found)) if found else ("parentKey", key)


def _stored_issue(request: Request, ref: str) -> dict[str, Any]:
    """The stored issue. A live read needs it too, so it cannot reach past what the form allows."""

    text = ref.strip().upper()
    if not text.isdigit():
        found = stored_ids(get_connector_integration(request).id, ISSUE, store.Filter("key", "eq", text))
        if not found:
            raise _not_stored("issue", text)
        text = min(found)
    return _stored(request, ISSUE, text)


def _project_id(request: Request, wanted: str | None) -> str | None:
    if wanted is None:
        return None
    text = wanted.strip()
    integration_id = get_connector_integration(request).id
    found = stored_ids(integration_id, PROJECT, store.Filter("key", "eq", text.upper()))
    if found:
        return min(found)
    if _is_stored(request, PROJECT, text):
        return text
    raise _not_stored("project", text)


def _sprint_id(request: Request, wanted: str | None) -> str | None:
    if wanted is None:
        return None
    text = wanted.strip()
    integration_id = get_connector_integration(request).id
    if _is_stored(request, SPRINT, text):
        return text
    named = sorted(stored_ids(integration_id, SPRINT, store.Filter("name", "eq", text)), key=int)
    if len(named) > 1:
        raise ApiError(
            "invalid_request",
            f"{len(named)} sprints have the name {text}.",
            hint="Send the id of one of them.",
            details={"ids": named},
        )
    if not named:
        raise _not_stored("sprint", text)
    return named[0]


def _assignee(wanted: str | None) -> tuple[str, str | None]:
    if wanted is None:
        return "assigneeId", None
    text = wanted.strip()
    if text.lower() == UNASSIGNED:
        return "assigneeId", ""
    if "@" in text:
        return "assigneeEmail", email_key(text)
    # A name has a space or a capital letter, and is short. An account id has neither and is long.
    is_id = len(text) >= 20 and " " not in text and text == text.lower()
    return ("assigneeId" if is_id else "assigneeName"), text


def _not_stored(thing: str, value: str) -> ApiError:
    return ApiError(
        "not_found",
        f"No {thing} {value} is stored.",
        hint="Only the projects chosen on the form are stored. A new one is there after the next sync.",
    )


def _moment(name: str, text: str | None) -> str | None:
    if text is None:
        return None
    moment = read_moment(text)
    if moment is None:
        raise ApiError(
            "invalid_request",
            f"{name} must be an ISO 8601 time with an offset.",
            hint="Send a time such as 2026-01-05T00:00:00Z. In a URL, write a + as %2B.",
        )
    return moment.isoformat()


def _refuse_unknown(request: Request, filters: set[str]) -> None:
    """A misspelt filter must not quietly return everything."""

    known = {"limit", "cursor", *filters}
    for name in request.query_params:
        if name not in known:
            raise ApiError("invalid_request", f"Unknown query parameter {name}.", details={"allowed": sorted(known)})


def _refuse_nul(request: Request) -> None:
    if any("\x00" in value for value in request.query_params.values()):
        raise ApiError("invalid_request", "A value holds a NUL character.", hint="Remove it, then try again.")
