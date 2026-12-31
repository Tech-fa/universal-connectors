"""GitHub read endpoints. No endpoint changes GitHub."""

from __future__ import annotations

from collections.abc import Iterator
from itertools import islice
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
from app.kit import jobs as kit_jobs
from app.kit.errors import ApiError

from .client import PAGE, GitHubClient, Page
from .form import chosen_repositories
from .parse import (
    is_pull_request,
    parse_comment,
    parse_issue,
    parse_pull_request,
    parse_repository,
    parse_review_comment,
    read_moment,
)
from .resources import (
    COMMENT,
    COMMENT_PROPERTIES,
    ISSUE,
    ISSUE_PROPERTIES,
    PULL_REQUEST,
    PULL_REQUEST_PROPERTIES,
    RELEASE,
    RELEASE_PROPERTIES,
    REPOSITORY,
    REPOSITORY_PROPERTIES,
    RESOURCE_TYPES,
    SLUG,
)
from .stored import stored_records

router = APIRouter()

# One filter: the query parameter, the stored field it compares, and the value that was sent.
Wanted = tuple[str, str, Any]

NOBODY = "none"
MOST_COMMENTS = 500
FRESHNESS = (
    "The answer is as fresh as the last sync, which runs every 15 minutes. Start one sooner with"
    " `POST /api/integrations/{id}/sync`."
)
NO_WRITES = "None. It only reads what is stored here."
GITHUB_ERRORS = {
    "rate_limited": "GitHub asked to wait.",
    "service_unavailable": "GitHub did not answer.",
    "integration_disconnected": "GitHub rejected the token: it expired or was revoked.",
    "provider_scope_missing": "The token misses a permission, or its organization refuses it.",
}


def _model(name: str, properties: dict[str, Any]) -> type[BaseModel]:
    """An answer model from the resource declaration, so the two always agree."""

    types: dict[str, Any] = {"string": str, "integer": int, "boolean": bool, "array": list[str]}
    fields: dict[str, Any] = {}
    for key, item in properties.items():
        kind = item["type"]
        declared = types[kind[0]] | None if isinstance(kind, list) else types[kind]
        fields[key] = (declared, Field(description=item["description"], examples=item["examples"]))
    return create_model(name, **fields)


GitHubRepositoryOut = _model("GitHubRepositoryOut", REPOSITORY_PROPERTIES)
GitHubIssueOut = _model("GitHubIssueOut", ISSUE_PROPERTIES)
GitHubPullRequestOut = _model("GitHubPullRequestOut", PULL_REQUEST_PROPERTIES)
GitHubCommentOut = _model("GitHubCommentOut", COMMENT_PROPERTIES)
GitHubReleaseOut = _model("GitHubReleaseOut", RELEASE_PROPERTIES)


class GitHubThreadOut(BaseModel):
    type: Literal["issue", "pull_request"] = Field(description="Which of the two it is.", examples=["issue"])
    issue: GitHubIssueOut | None = Field(description="The issue, or null.")  # type: ignore[valid-type]
    pullRequest: GitHubPullRequestOut | None = Field(  # type: ignore[valid-type]
        description="The pull request, or null.", examples=[None]
    )
    comments: list[GitHubCommentOut] = Field(  # type: ignore[valid-type]
        description=f"The comments and review comments, the oldest first. At most {MOST_COMMENTS}."
    )
    hasMoreComments: bool = Field(
        description="True when there are more. List the comments with `repository` and `number` to read them all.",
        examples=[False],
    )


RecordId = Annotated[
    str, Path(pattern=r"^[0-9]{1,20}$", description="The `id` of an item in the list.", examples=["2001"])
]
CommentId = Annotated[
    str,
    Path(
        pattern=r"^(comment|review_comment)-[0-9]{1,20}$",
        description="The `id` of an item in the list.",
        examples=["comment-5001"],
    ),
]
RepositoryFilter = Annotated[
    str | None,
    Query(description="Keep one repository: its full name or its id.", examples=["octo-org/website"]),
]
AuthorFilter = Annotated[str | None, Query(description="Keep what this person wrote: the login.", examples=["octocat"])]
AssigneeFilter = Annotated[
    str | None, Query(description="Keep what is assigned to this person: the login.", examples=["hubot"])
]
LabelFilter = Annotated[
    str | None, Query(description="Keep what has this label, written as GitHub shows it.", examples=["bug"])
]
MilestoneFilter = Annotated[
    str | None,
    Query(description=f"Keep one milestone: its exact title. Send {NOBODY} for no milestone.", examples=["2.4"]),
]
UpdatedAfter = Annotated[
    str | None,
    Query(
        description="Keep what changed at this time or later: ISO 8601 with an offset.",
        examples=["2026-01-05T00:00:00Z"],
    ),
]
UpdatedBefore = Annotated[
    str | None,
    Query(
        description="Keep what last changed before this time: ISO 8601 with an offset.",
        examples=["2026-01-12T00:00:00Z"],
    ),
]
TextQuery = Annotated[str | None, Query(description="Search for these whole words. See above.", examples=["checkout"])]
Sort = Annotated[
    Literal["-updated", "updated", "-created", "created"],
    Query(description="By last change or by creation. A minus puts the latest first.", examples=["-updated"]),
]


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
            "not_found": not_found or "No stored repository has the value of `repository`.",
        },
        response=PageOf[response],
    )


def _one_docs(*, thing: str, response: type[BaseModel]) -> dict[str, Any]:
    return endpoint_docs(
        summary=f"Read one {thing}",
        what=f"Returns one stored {thing}.",
        when=f"Use it with an id from a list. {FRESHNESS}",
        side_effects=NO_WRITES,
        errors={"not_found": f"No {thing} with this id is stored."},
        response=response,
    )


@router.get(
    "/repositories",
    **_list_docs(
        summary="List repositories",
        what="Returns the stored repositories by name. `q` searches the name and the description.",
        when="Use it to see which repositories this integration has.",
        response=GitHubRepositoryOut,
        bad="or `q` is empty.",
        not_found="The resource is not available.",
    ),
)
def list_repositories(request: Request, page: PageParams, q: TextQuery = None) -> dict[str, Any]:
    return _list(request, page, REPOSITORY, ("q", "q", q), sort="fullName")


@router.get("/repositories/{record_id}", **_one_docs(thing="repository", response=GitHubRepositoryOut))
def read_repository(request: Request, record_id: RecordId) -> dict[str, Any]:
    return _stored(request, REPOSITORY, record_id)


@router.get(
    "/issues",
    **_list_docs(
        summary="List issues",
        what="Returns stored issues, the last changed first unless you send `sort`. Pull requests are not in this"
        " list. `q` searches the title and the text.",
        when="Use it to find the issue that a message or a meeting is about.",
        response=GitHubIssueOut,
        bad="a time is not valid, or `q` is empty.",
    ),
)
def list_issues(
    request: Request,
    page: PageParams,
    repository: RepositoryFilter = None,
    state: Annotated[
        Literal["open", "closed"] | None, Query(description="Keep issues in this state.", examples=["open"])
    ] = None,
    type: Annotated[  # noqa: A002
        str | None, Query(description="Keep issues of this type, as GitHub shows it.", examples=["Bug"])
    ] = None,
    label: LabelFilter = None,
    author: AuthorFilter = None,
    assignee: AssigneeFilter = None,
    milestone: MilestoneFilter = None,
    updated_after: UpdatedAfter = None,
    updated_before: UpdatedBefore = None,
    q: TextQuery = None,
    sort: Sort = "-updated",
) -> dict[str, Any]:
    return _list(
        request,
        page,
        ISSUE,
        ("repository", "repositoryId", _repository_id(request, repository)),
        ("state", "state", state),
        ("type", "type", type),
        *_thread_filters(label, author, assignee, milestone, updated_after, updated_before, q),
        ("sort", "sort", f"{sort}At"),
    )


@router.get("/issues/{record_id}", **_one_docs(thing="issue", response=GitHubIssueOut))
def read_issue(request: Request, record_id: RecordId) -> dict[str, Any]:
    return _stored(request, ISSUE, record_id)


@router.get(
    "/pull-requests",
    **_list_docs(
        summary="List pull requests",
        what="Returns stored pull requests, the last changed first unless you send `sort`. `q` searches the title and"
        " the text.",
        when="Send `state=open` to see what is in progress, or `reviewer` to see whose review is awaited.",
        response=GitHubPullRequestOut,
        bad="a time is not valid, or `q` is empty.",
    ),
)
def list_pull_requests(
    request: Request,
    page: PageParams,
    repository: RepositoryFilter = None,
    state: Annotated[
        Literal["open", "closed", "merged"] | None,
        Query(description="Keep pull requests in this state. closed leaves out the merged ones.", examples=["open"]),
    ] = None,
    label: LabelFilter = None,
    author: AuthorFilter = None,
    assignee: AssigneeFilter = None,
    reviewer: Annotated[
        str | None, Query(description="Keep what still needs a review by this person: the login.", examples=["hubot"])
    ] = None,
    milestone: MilestoneFilter = None,
    updated_after: UpdatedAfter = None,
    updated_before: UpdatedBefore = None,
    q: TextQuery = None,
    sort: Sort = "-updated",
) -> dict[str, Any]:
    return _list(
        request,
        page,
        PULL_REQUEST,
        ("repository", "repositoryId", _repository_id(request, repository)),
        ("state", "state", state),
        ("reviewer", "reviewers[contains]", _login(reviewer)),
        *_thread_filters(label, author, assignee, milestone, updated_after, updated_before, q),
        ("sort", "sort", f"{sort}At"),
    )


@router.get("/pull-requests/{record_id}", **_one_docs(thing="pull request", response=GitHubPullRequestOut))
def read_pull_request(request: Request, record_id: RecordId) -> dict[str, Any]:
    return _stored(request, PULL_REQUEST, record_id)


@router.get(
    "/comments",
    **_list_docs(
        summary="List comments",
        what="Returns stored comments on issues and pull requests, the oldest first unless you send `sort`. `kind`"
        " tells a review comment on a line of code from a normal one. `q` searches the text.",
        when="Send `repository` and `number` to read one discussion.",
        response=GitHubCommentOut,
        bad="`number` comes without `repository`, a time is not valid, or `q` is empty.",
    ),
)
def list_comments(
    request: Request,
    page: PageParams,
    repository: RepositoryFilter = None,
    number: Annotated[
        int | None,
        Query(
            ge=1, le=2**53, description="Keep one issue or pull request. Send `repository` with it.", examples=[42]
        ),
    ] = None,
    author: AuthorFilter = None,
    updated_after: UpdatedAfter = None,
    updated_before: UpdatedBefore = None,
    q: TextQuery = None,
    sort: Sort = "created",
) -> dict[str, Any]:
    if number is not None and repository is None:
        raise ApiError(
            "invalid_request",
            "number needs repository, because every repository counts from 1.",
            hint="Send repository too.",
        )
    return _list(
        request,
        page,
        COMMENT,
        ("repository", "repositoryId", _repository_id(request, repository)),
        ("number", "number", number),
        ("author", "author", _login(author)),
        ("updated_after", "updatedAt[gte]", _moment("updated_after", updated_after)),
        ("updated_before", "updatedAt[lt]", _moment("updated_before", updated_before)),
        ("q", "q", q),
        ("sort", "sort", f"{sort}At"),
    )


@router.get("/comments/{record_id}", **_one_docs(thing="comment", response=GitHubCommentOut))
def read_comment(request: Request, record_id: CommentId) -> dict[str, Any]:
    return _stored(request, COMMENT, record_id)


@router.get(
    "/releases",
    **_list_docs(
        summary="List releases",
        what="Returns stored releases, the last published first unless you send `sort`. `q` searches the tag, the"
        " title and the notes. A draft has no `publishedAt`, and comes first.",
        when="Use it to see what was released, and when.",
        response=GitHubReleaseOut,
        bad="or `q` is empty.",
    ),
)
def list_releases(
    request: Request,
    page: PageParams,
    repository: RepositoryFilter = None,
    tag: Annotated[str | None, Query(description="Keep the release of this Git tag.", examples=["v2.4.0"])] = None,
    q: TextQuery = None,
    sort: Annotated[
        Literal["-published", "published"],
        Query(description="By publication. A minus puts the latest first.", examples=["-published"]),
    ] = "-published",
) -> dict[str, Any]:
    return _list(
        request,
        page,
        RELEASE,
        ("repository", "repositoryId", _repository_id(request, repository)),
        ("tag", "tag", tag),
        ("q", "q", q),
        ("sort", "sort", f"{sort}At"),
    )


@router.get("/releases/{record_id}", **_one_docs(thing="release", response=GitHubReleaseOut))
def read_release(request: Request, record_id: RecordId) -> dict[str, Any]:
    return _stored(request, RELEASE, record_id)


@router.get(
    "/threads/{owner}/{name}/{number}",
    **endpoint_docs(
        summary="Read one issue or pull request with its comments",
        what="Returns the issue or pull request with this number, and its comments. `live=true` reads them from GitHub.",
        when="Use it with a link or a mention such as octo-org/website#42, when you do not know which of the two it is."
        f" Send `live=true` when the stored copy may be out of date. {FRESHNESS}",
        side_effects="None. A live read calls GitHub and does not write the store.",
        errors={
            "not_found": "The repository is not stored, or it has no issue or pull request with this number.",
            "invalid_request": "On a live read, GitHub refused the call.",
            "invalid_cursor": "A page cursor was not valid while the stored records were read.",
            **GITHUB_ERRORS,
        },
        response=GitHubThreadOut,
    ),
)
def read_thread(
    request: Request,
    owner: Annotated[str, Path(max_length=100, description="The owner of the repository.", examples=["octo-org"])],
    name: Annotated[str, Path(max_length=100, description="The name of the repository.", examples=["website"])],
    number: Annotated[int, Path(ge=1, le=2**53, description="The number after the #.", examples=[42])],
    live: Annotated[
        bool, Query(description="When true, read it from GitHub instead of the store.", examples=[False])
    ] = False,
) -> dict[str, Any]:
    repository = _repository(request, f"{owner}/{name}")
    issue, pull_request, comments = (_live_thread if live else _stored_thread)(request, repository, number)
    comments.sort(key=lambda comment: (comment["createdAt"] or "", comment["id"]))
    return {
        "type": "issue" if issue else "pull_request",
        "issue": issue,
        "pullRequest": pull_request,
        "comments": comments[:MOST_COMMENTS],
        "hasMoreComments": len(comments) > MOST_COMMENTS,
    }


# An issue or a pull request, one of the two, and its comments.
Thread = tuple[dict[str, Any] | None, dict[str, Any] | None, list[dict[str, Any]]]


def _stored_thread(request: Request, repository: dict[str, Any], number: int) -> Thread:
    integration_id = get_connector_integration(request).id
    these = (store.Filter("repositoryId", "eq", repository["id"]), store.Filter("number", "eq", str(number)))
    found = [
        next((item["data"] for item in stored_records(integration_id, resource, *these)), None)
        for resource in (ISSUE, PULL_REQUEST)
    ]
    if found == [None, None]:
        raise _not_stored("issue or pull request", f"{repository['fullName']}#{number}")
    comments = [item["data"] for item in stored_records(integration_id, COMMENT, *these)]
    return found[0], found[1], comments


def _live_thread(request: Request, repository: dict[str, Any], number: int) -> Thread:
    position = kit_jobs.read_position(get_connector_integration(request).id, REPOSITORY) or {}
    settings = get_connector_settings(request)
    # The form can have changed since the last sync, and may use a name that the repository had before.
    state = position.get("repositories", {}).get(repository["id"], {})
    if {state.get("name"), repository["fullName"].lower()}.isdisjoint(chosen_repositories(settings)[0]):
        raise _not_stored("repository", repository["fullName"])
    client = GitHubClient(settings, expires_at=read_moment(position.get("token_ends")))
    now = parse_repository(client.repository(repository["fullName"]))
    what = f"issue or pull request {repository['fullName']}#{number}"
    path = f"/repos/{now['fullName']}"
    raw = client.one(f"{path}/issues/{number}", what=what)
    # The name can belong to another repository by now, and a transferred issue leads to another one too.
    place = str(raw.get("repository_url") or "").lower()
    if now["id"] != repository["id"] or not place.endswith(path.lower()):
        raise ApiError("not_found", f"GitHub has no {what} any more.", hint="It may have been transferred.")
    comments = [
        parse_comment(item, now)
        for page in _first_pages(client, f"{path}/issues/{number}/comments", what=f"comments of {what}")
        for item in page.items
    ]
    if not is_pull_request(raw):
        return parse_issue(raw, now), None, comments
    comments += [
        parse_review_comment(item, now)
        for page in _first_pages(client, f"{path}/pulls/{number}/comments", what=f"review comments of {what}")
        for item in page.items
    ]
    return None, parse_pull_request(client.one(f"{path}/pulls/{number}", what=what), now), comments


def _first_pages(client: GitHubClient, path: str, *, what: str) -> Iterator[Page]:
    """The pages up to the most comments that are returned, and one more to see whether there are others."""

    return islice(client.pages(path, {}, what=what), MOST_COMMENTS // int(PAGE) + 1)


def _thread_filters(
    label: str | None,
    author: str | None,
    assignee: str | None,
    milestone: str | None,
    updated_after: str | None,
    updated_before: str | None,
    q: str | None,
) -> tuple[Wanted, ...]:
    """The filters that issues and pull requests share."""

    return (
        ("label", "labels[contains]", label),
        ("author", "author", _login(author)),
        ("assignee", "assignees[contains]", _login(assignee)),
        ("milestone", "milestone", "" if milestone == NOBODY else milestone),
        ("updated_after", "updatedAt[gte]", _moment("updated_after", updated_after)),
        ("updated_before", "updatedAt[lt]", _moment("updated_before", updated_before)),
        ("q", "q", q),
    )


def _list(request: Request, page: Any, resource: str, *wanted: Wanted, sort: str = "") -> dict[str, Any]:
    _refuse_unknown(request, {name for name, _field, _value in wanted})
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
        raise _not_stored(resource.partition(".")[2].replace("_", " "), record_id) from exc
    data: dict[str, Any] = record["data"]
    return data


def _repository(request: Request, wanted: str) -> dict[str, Any]:
    """The stored repository with this name in any case, or with this id."""

    text = wanted.strip().lower()
    for item in stored_records(get_connector_integration(request).id, REPOSITORY):
        data: dict[str, Any] = item["data"]
        if text in {data["id"], data["fullName"].lower()}:
            return data
    raise _not_stored("repository", wanted)


def _repository_id(request: Request, wanted: str | None) -> str | None:
    return None if wanted is None else str(_repository(request, wanted)["id"])


def _not_stored(thing: str, value: str) -> ApiError:
    return ApiError(
        "not_found",
        f"No {thing} {value} is stored.",
        hint="Only the repositories on the form are stored. A new one is there after the next sync.",
    )


def _login(text: str | None) -> str | None:
    return None if text is None else text.strip().removeprefix("@").lower()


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
    for name, value in request.query_params.multi_items():
        if name not in known:
            raise ApiError("invalid_request", f"Unknown query parameter {name}.", details={"allowed": sorted(known)})
        if "\x00" in value:
            raise ApiError("invalid_request", "A value holds a NUL character.", hint="Remove it, then try again.")
