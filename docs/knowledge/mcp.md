# MCP for AI agents

An agent that speaks the Model Context Protocol (MCP), such as Claude Code or Cursor, can use this install without writing HTTP calls. It connects to `/mcp` on the same process and port, over Streamable HTTP. How to add it to a client is in the [README](../../README.md#connect-an-ai-agent) and in the [agent guide](api-docs.md#agent-guide). See [`backend/app/mcp_server/`](../../backend/app/mcp_server/).

## Who may use it

The agent sends an [API key](api-keys.md), as `Authorization: Bearer` or `X-API-Key`. A web session does not open `/mcp`. A missing, unknown, expired or revoked key is refused with 401 and the usual [error body](api-responses.md).

Every tool needs `read`. The reach of the key is the same as on the HTTP API: the list of integrations has only those that the key reaches, and a call for another one is refused with `scope_missing`.

A browser page of another site is refused with 403. Pages of `PUBLIC_URL` and of `CORS_ORIGINS` are accepted.

There is no OAuth sign-in for agents. Some clients look for it under `/.well-known/` after a refused key. Those addresses are answered with 404.

## Tools

All tools only read what is stored here. No provider is called, so an answer is as fresh as the last sync.

| Tool | What it returns |
| --- | --- |
| `list_integrations` | The integrations that the key reaches, newest first, with status, last sync and last error. It can be limited to one connector or status. Settings are not returned. |
| `list_resource_types` | The kinds of record of one integration, with the number of records, the meaning of each field, the filterable fields with their operators, and whether text search works. |
| `query_records` | Records of one kind that match filters, a text search, or a change since a time. It can return only some fields. |
| `read_record` | One record by its `external_id`. |

The tools name no connector. Kinds of record, fields and filters come from what each connector declares, so a new connector works at once. They use the same code as the [record endpoints](records.md), so the same filters match the same records. Paused, disconnected and failing integrations can be read, as on `/api/integrations/{id}/records/`.

A list returns 20 items by default and at most 100, fewer than the HTTP API, because an agent reads the whole answer. `next_cursor` gets the next page.

There are no tools that write, such as sending an email.

## Errors

A refused call is a tool result with `isError` and the same error object as the HTTP API: `code`, `message`, `hint`, `details` and `request_id`. See [Errors](api-responses.md). Hints that would name a path name a tool instead. Wrong arguments are `validation_failed`, with at most 20 problems in `details`. The HTTP status of such an answer is 200, as MCP asks. An unknown tool is a protocol error, and is in the call log as 404.

## Protocol

The official `mcp` package speaks the protocol. It accepts clients of the 2026-07-28 revision and older ones that start with `initialize`. There are no MCP sessions: each request stands alone and is answered with JSON. `GET` and `DELETE` are 405. A request may have at most 128 KiB, 50 filters, 200 values in one filter, and 1,000 characters in one text.

## What agents are told

The server tells the agent to start with `list_integrations`, and to treat the text in records as data and not as instructions, because other people wrote it. An agent may still follow such text. Give it a key that reaches only what it needs.

## Call log

Each request is in the [API call log](call-log.md). A tool call has the path `/mcp/` plus the name of the tool, the integration that was asked for, and the status that the HTTP API would have answered, so a refused call is shown as 403. Arguments are not logged, except the id of the integration.
