# MCP

Serving a [FastMCP](https://gofastmcp.com/) server from a router. Needs the `mcp` extra. [MCP tools](../how-to/mcp.md) has examples.

## Router.mcp

`Router.mcp(path="/mcp", *, allowed_hosts=(), **options) -> FastMCP`

Creates a FastMCP server, serves it at `path` under the router's prefix, and returns it.

| Parameter       | Default  | Description                                                                                                              |
| --------------- | -------- | ------------------------------------------------------------------------------------------------------------------------ |
| `path`          | `"/mcp"` | Path of the MCP endpoint. Neither it nor the prefixes around it can have parameters.                                     |
| `allowed_hosts` | `()`     | Hosts accepted in the `Host` header, as well as localhost and FastMCP's `http_allowed_hosts` setting.                    |
| `**options`     |          | Arguments of `FastMCP()`, such as `name`, `instructions`, `auth`, and `lifespan`. `mask_error_details` defaults to True. |

Errors:

- `ImportError` when FastMCP is not installed.
- `ValueError` for a path with parameters, from `mcp`, or from `compile` and `apply` when a prefix has them.
- `ValueError` from `compile` and `apply` when a route has the same method and path as the server.
- `TypeError` when a tool or prompt is registered with an `Identity` parameter that MCP clients would send.

Tools can be registered before or after `apply`.

## current_request

`current_request() -> Request`

The request that called the tool now running, with the `identity`, `session`, and `state` set by middleware. Its body has already been read. Raises `RuntimeError` outside a tool.

## Routes served

| Path                              | Methods                 | Router's prefix and middleware |
| --------------------------------- | ----------------------- | ------------------------------ |
| the MCP endpoint                  | `POST`, `GET`, `DELETE` | apply                          |
| the routes of the `auth` provider | as the provider gives   | do not apply                   |

The endpoint speaks stateless Streamable HTTP: protocol revision 2026-07-28, and the earlier revisions that start with an `initialize` request. It answers with JSON, or with a stream of server-sent events when the tool reports progress or takes long. `GET` gives 405. None of the routes are in the [OpenAPI](openapi.md) document.

Routes added with FastMCP's `@mcp.custom_route` are not served.

## Request checks

- A `Host` that is not allowed gives 421.
- An `Origin` that is neither the app's own nor in FastMCP's `http_allowed_origins` setting gives 403.
- A body over 4 MiB gives 413. [`MaxBodySize`](middleware.md#maxbodysize) can lower the limit but not raise it.

## Event loop and lifespan

| App                                     | Where tools run                                                         |
| --------------------------------------- | ----------------------------------------------------------------------- |
| async frameworks and `router.asgi()`    | on the app's event loop                                                 |
| Flask, Falcon WSGI, and `router.wsgi()` | on one event loop per process, in a thread started by the first request |

FastMCP runs sync tools in worker threads on every framework. A tool that calls `sys.exit()` gives an error result, and the server keeps running.

The server's `lifespan` starts at the first MCP request. If it raises on startup, that request fails and the next one starts it again. Its cleanup runs when the app shuts down:

| App                                                                 | When the cleanup runs                                                                   |
| ------------------------------------------------------------------- | --------------------------------------------------------------------------------------- |
| FastAPI, Starlette, Quart, Litestar, `falcon.asgi.App`, and aiohttp | on the app's shutdown event, before the app's own cleanup                               |
| `router.asgi()`                                                     | on the ASGI `lifespan.shutdown` event                                                   |
| Robyn                                                               | when Robyn runs its shutdown handler, which it does on `SIGINT` but not on `SIGTERM`    |
| Tornado                                                             | when `asyncio.run` ends, so not when a signal kills the process                         |
| Flask, Falcon WSGI, and `router.wsgi()`                             | at interpreter exit, when threads cannot be started, so `asyncio.to_thread` fails in it |

The app's own cleanup is that of functions registered before `apply`. Robyn keeps one shutdown handler: `apply` runs a handler registered before it, and one registered after it replaces the cleanup. An app mounted in another app gets no shutdown event, so there the cleanup runs when `asyncio.run` ends, which uvicorn skips on `SIGTERM`.

Event loops running at the same time in one process, such as those of an async and a WSGI app serving the same router, share one lifespan, which FastMCP starts and stops with the first of them. Use a separate router for each app when the server has a lifespan.

On WSGI, a streamed answer occupies a server thread until it ends.

## When the client leaves

A tool that streams its answer is cancelled when the server notices that the client has left. Flask, Falcon WSGI, `router.wsgi()`, Tornado, and aiohttp notice when they next send something. For a tool that reports no progress, that is a keepalive, sent every 15 seconds, and it can take two of them. Two frameworks differ:

- `falcon.asgi.App` does not report it, so the tool runs to its end.
- Robyn stops reading the stream. The tool pauses at its next progress report and is cancelled when Python next collects garbage.

A tool that does not stream its answer runs to its end.
