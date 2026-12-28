# API documentation

The API describes itself, so that a program such as an AI agent can use it with nothing else.

- `/openapi.json` — the description, in OpenAPI 3.1.
- `/docs` — the same description in Swagger UI.
- `/redoc` — the same description in ReDoc.
- `/llms.txt` — a short markdown guide for an agent, with links.
- `/docs/agents.md` — the full markdown guide for an agent.

All five open without a session or an API key. The app serves the Swagger UI and ReDoc files itself, from [`backend/app/api_docs/`](../../backend/app/api_docs/README.md), so the pages need no other host and their security policy names none.

## Agent guide

`/llms.txt` and `/docs/agents.md` explain authentication, the concepts (connector, integration, record, scope), how to find integration ids, the endpoint catalogue, workflows, errors, pagination, idempotency and limits. Both are generated from `/openapi.json` when they are read, so a new endpoint appears with no other change. The full guide lists every error code in the OpenAPI error schema. They contain `PUBLIC_URL` and the enabled connectors, and nothing else from this install.

A connector may declare `workflows`: each workflow is a name and steps, and each step names an OpenAPI operation id. [`backend/tests/test_agent_guide.py`](../../backend/tests/test_agent_guide.py) fails when a step names an operation that is not in the document, and names the workflow and the operation. See [`backend/app/agent_guide.py`](../../backend/app/agent_guide.py).

## What it covers

Every management endpoint under `/api`, and for each enabled connector its own endpoints and its [record endpoints](records.md). Connector paths are shown with `{integration_id}`. The description is built again when the connectors are mounted at start.

The paths that only refuse unknown addresses, and the pages of the web app, are not listed.

## What each operation says

Each operation has a summary, and a description with what it does and these sections:

| Section | Where it comes from |
| --- | --- |
| When to use it | Written on the route. |
| Side effects | Written on the route. |
| Access | The scope dependency of the route, and the list of calls that are public or need a session. |
| Idempotency | Whether the route depends on `require_idempotency` or `refuse_idempotency_key`. |
| Error codes | The codes that the dependencies can return, and those written on the route. |

Each [error code](api-responses.md#codes) is listed under its HTTP status, with when it happens and an example. Each operation has a full example of its answer, and of its body when it takes one. Examples use made-up data. When a route gives no full example, it is put together from the examples of the fields.

The record endpoints of a connector use the JSON Schema that the connector declares for each resource. They list one query parameter for each filterable field, `q` when a resource can be searched, and the allowed values of `sort`. The record paths under `/api/integrations/{integration_id}/` serve every connector, so they describe filters in general and point to `GET /api/integrations/{integration_id}/resources` for the field names.

See [`backend/app/openapi.py`](../../backend/app/openapi.py).

## Documenting a new endpoint

Pass `endpoint_docs(...)` to the route decorator, and give every field and parameter a `description` and `examples`. A connector imports `endpoint_docs` from the kit. A resource type needs a `description` and `examples` on each property of its schema. See [`backend/app/endpoint_docs.py`](../../backend/app/endpoint_docs.py).

[`backend/tests/test_openapi_quality.py`](../../backend/tests/test_openapi_quality.py) fails when a route is missing from the description, when an operation, parameter or field has no description, type or example, when an example does not fit its schema, or when the code of a handler or of one of its dependencies raises an error code that the operation does not list. The message names the route and the field. It covers the connectors in `CONNECTORS` and the test connectors.

The Gmail `account` operation is in the description, but its text and examples are not complete yet. The test names it in `NOT_DOCUMENTED_YET` and lets only that one through. It fails when that operation is complete and still in the list. The Gmail record list and read-one paths are complete, because each `gmail.message`, `gmail.thread` and `gmail.label` field has a description and an example.
