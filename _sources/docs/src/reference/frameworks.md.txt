# Framework support

`apply` chooses a backend from the app's class or its base classes, and raises `TypeError` for an app of any other class. [How to apply a router to each framework](../how-to/frameworks.md#how-to-apply-a-router-to-each-framework) has a runnable example for each one.

## Supported frameworks

| Framework           | `apply` accepts                    | Extra to install                                | Served by      |
| ------------------- | ---------------------------------- | ----------------------------------------------- | -------------- |
| FastAPI             | `fastapi.FastAPI`                  | `baseroute[fastapi]`                            | an ASGI server |
| Starlette           | `starlette.applications.Starlette` | `baseroute[starlette]`                          | an ASGI server |
| Flask               | `flask.Flask`                      | `baseroute[flask]`, which installs `flask-sock` | a WSGI server  |
| Quart               | `quart.Quart`                      | `baseroute[quart]`                              | an ASGI server |
| Tornado             | `tornado.web.Application`          | `baseroute[tornado]`                            | Tornado        |
| Robyn               | `robyn.Robyn`                      | `baseroute[robyn]`                              | Robyn          |
| Falcon (WSGI)       | `falcon.App`                       | `baseroute[falcon]`                             | a WSGI server  |
| Falcon (ASGI)       | `falcon.asgi.App`                  | `baseroute[falcon]`                             | an ASGI server |
| aiohttp             | `aiohttp.web.Application`          | `baseroute[aiohttp]`                            | aiohttp        |
| Litestar            | `litestar.Litestar`                | `baseroute[litestar]`                           | an ASGI server |
| No framework (ASGI) | not used: `router.asgi()`          | none                                            | an ASGI server |
| No framework (WSGI) | not used: `router.wsgi()`          | none                                            | a WSGI server  |

The `pydantic`, `msgspec`, `oauth`, and `mcp` extras work with every framework: `pydantic` and `msgspec` for [validation](handlers.md), `oauth` for [`OAuthBearer`](authentication.md#oauthbearer) and [`OAuthLogin`](authentication.md#oauthlogin), and `mcp` for [`Router.mcp`](mcp.md).

## Features

| App                                | Websockets                                       | Request body       | Client port | Mounted ASGI apps | API docs                                      |
| ---------------------------------- | ------------------------------------------------ | ------------------ | ----------- | ----------------- | --------------------------------------------- |
| `fastapi.FastAPI`                  | yes                                              | streamed           | yes         | yes               | FastAPI's own, at `/docs` and `/openapi.json` |
| `starlette.applications.Starlette` | yes                                              | streamed           | yes         | yes               | `apply(app, openapi=OpenAPI(...))`            |
| `flask.Flask`                      | with `flask-sock`                                | streamed           | yes         | no                | `apply(app, openapi=OpenAPI(...))`            |
| `quart.Quart`                      | yes                                              | streamed           | yes         | yes               | `apply(app, openapi=OpenAPI(...))`            |
| `tornado.web.Application`          | yes                                              | streamed           | no          | no                | `apply(app, openapi=OpenAPI(...))`            |
| `robyn.Robyn`                      | without path parameters, close codes, or headers | [buffered](#robyn) | no          | no                | Robyn's own, at `/docs` and `/openapi.json`   |
| `falcon.App`                       | no                                               | streamed           | yes         | no                | `apply(app, openapi=OpenAPI(...))`            |
| `falcon.asgi.App`                  | yes                                              | streamed           | yes         | yes               | `apply(app, openapi=OpenAPI(...))`            |
| `aiohttp.web.Application`          | yes                                              | streamed           | yes         | no                | `apply(app, openapi=OpenAPI(...))`            |
| `litestar.Litestar`                | yes                                              | streamed           | yes         | yes               | Litestar's own, at `/schema`                  |
| `router.asgi()`                    | yes                                              | streamed           | yes         | yes               | `router.asgi(openapi=OpenAPI(...))`           |
| `router.wsgi()`                    | no                                               | streamed           | yes         | no                | `router.wsgi(openapi=OpenAPI(...))`           |

On FastAPI, Robyn, and Litestar, `apply` adds the routes to the framework's own OpenAPI document and ignores `openapi`. A Robyn or Litestar app created with OpenAPI disabled is treated like the other frameworks. See [OpenAPI](openapi.md).

Applying a router with websocket routes to `falcon.App` raises `ValueError`, and applying a router with mounts to an app without mounted ASGI apps raises `TypeError`. `router.wsgi()` raises `TypeError` for a router with websocket routes or mounts.

Other differences are listed with the feature they affect:

- trailing slashes: [Path templates](router.md#path-templates);
- where sync handlers run: [Handlers](handlers.md);
- when background tasks run: [Background tasks](responses.md#background-tasks);
- how files are sent: [File responses](responses.md#file-responses);
- the frameworks' own body size limits: [MaxBodySize](middleware.md#maxbodysize);
- where MCP tools run, and when they are cancelled: [MCP](mcp.md#event-loop-and-lifespan);
- how mounted apps are attached: [Mounted ASGI apps](router.md#mounted-asgi-apps).

## Routing

Each route path becomes one native route that dispatches by method. HEAD requests use the GET handler when no HEAD handler is registered. The framework rejects methods not registered on a path, usually with 405. Litestar answers `OPTIONS` itself, with 204 and an `Allow` header, on paths without an `OPTIONS` route.

## Root path

`root_path` comes from:

| App class                                                                                                                     | `root_path`                                      |
| ----------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------ |
| `fastapi.FastAPI`, `starlette.applications.Starlette`, `quart.Quart`, `falcon.asgi.App`, `litestar.Litestar`, `router.asgi()` | the ASGI scope's `root_path`                     |
| `flask.Flask`, `falcon.App`, `router.wsgi()`                                                                                  | WSGI `SCRIPT_NAME`                               |
| `tornado.web.Application`, `aiohttp.web.Application`, `robyn.Robyn`                                                           | always `""`; these frameworks have no equivalent |

On FastAPI and Starlette, `url` is built from the ASGI `path` alone, so it includes the root path only when the server puts it there: uvicorn adds the root path to the path it receives, and hypercorn passes the path on as received. Quart and Litestar add the root path to a `path` that does not start with it, and `falcon.asgi.App` always adds it.

Routes are matched by the framework against the path after the root path. uvicorn includes the root path in the ASGI `path`, and every ASGI framework above removes it before matching except `falcon.asgi.App` (as of Falcon 4.4), which matches the whole `path`: under `uvicorn --root-path` its routes, its own and baseroute's, answer 404 unless the root path is removed from `path` before the request reaches Falcon.

## Websocket handshakes

Tornado and Robyn accept a websocket before baseroute runs any middleware or handler, so on a route with `accept=False` the handshake has already completed and `accept()` does nothing; a refusal closes the open connection. aiohttp accepts a refused connection before closing it, so the client receives the close code and reason. On the ASGI frameworks a connection refused before `accept()` fails the handshake, and servers such as uvicorn answer it with 403.

## Per-framework notes

### Flask

Websocket routes need `flask-sock`, which the `flask` extra installs; without it, `apply` raises `ImportError` for a router with websocket routes. `flask-sock` works with some WSGI servers, such as the development server and gunicorn, but not with every one.

### Quart

Quart cancels a websocket handler when the client disconnects, so `receive` does not raise `WebSocketDisconnect` and code after `async for message in ws` does not run. Cleanup in a `finally` block still runs.

### Tornado

Tornado passes the body on as it arrives, up to its `max_body_size` (100 MB by default).

### Robyn

Robyn's Rust server reads the whole body before it calls Python, and Robyn's `Request` (as of 0.88) exposes only the complete `body`, so `request.stream()` yields it as one chunk.

Robyn parses multipart bodies itself: `FormData` keys uploaded files by filename instead of field name, with content type `application/octet-stream`. `form()` checks its limits against the form Robyn parsed, so a form over a limit gets the same 400 response as on other frameworks, but only after Robyn has read and parsed the whole body. Robyn keeps one value per field name, so repeated field names count once. Urlencoded bodies are parsed by baseroute on every framework.

Robyn passes path parameters and query strings on without percent-decoding them ([Robyn issue #1438](https://github.com/sparckles/Robyn/issues/1438)). baseroute decodes both, so handlers get the same values as on other frameworks.

Websocket routes cannot have path parameters: `apply` raises `ValueError` for one. Robyn closes a websocket without sending a code or reason.

Robyn (as of 0.88) does not report a failed send: sends to a client that has left do nothing, and Robyn cancels the handler five seconds after the client disconnects.

Robyn sends every `StreamingResponse` chunked, without `content-length`, and adds its own `cache-control`, `pragma`, `expires`, and `x-accel-buffering` headers.

With `native_json=True`, Robyn encodes JSON results; see [Robyn JSON encoding](#robyn-json-encoding).

### Falcon (ASGI)

Falcon ASGI checks for client disconnects only while sending its own `resp.sse` events, so on `falcon.asgi.App` a streaming response keeps pulling from its iterable after the client leaves, until the iterable ends.

### aiohttp

aiohttp freezes an app's router when the app starts, so `apply` must be called before `web.run_app(app)` or `AppRunner.setup()`; applying to a started app raises `RuntimeError`. aiohttp adds `content-type: application/octet-stream` to responses that have a body but no content type.

## Plain ASGI and WSGI apps

`router.asgi()` and `router.wsgi()` route requests themselves:

- Paths are matched against routes in the order they were registered. A path value that does not convert, such as `x` for an `int` parameter, gets 404 without trying later routes.
- A path that matches no route gets 404. A path that matches a route without the request's method gets 405, with an `allow` header listing the route's methods.
- `HEAD` is answered by the `GET` handler, with the headers of the `GET` response and no body.
- The path matched is the path after the root path. The ASGI app removes the scope's `root_path` from `path` when `path` starts with it, as uvicorn sends it. The WSGI app matches `PATH_INFO`.

The ASGI app:

- Answers `lifespan` startup and shutdown at once.
- Refuses a websocket connection to a path with no websocket route by closing it before accepting, which servers answer with 403.
- Stops a streaming response when the server reports that the client left, closing the handler's generator.
- Sends a `FileResponse` with `http.response.pathsend` when the server offers it.
- Lets an exception not handled by baseroute reach the server, which answers 500 if the response has not started.

The WSGI app:

- Reads at most `CONTENT_LENGTH` bytes of the body. Without `CONTENT_LENGTH`, it reads to the end of the input only if the server sets `wsgi.input_terminated`, as servers do for chunked bodies; otherwise the body is empty.
- Sends a `FileResponse` with the server's `wsgi.file_wrapper` when there is one.
- Runs background tasks when the server closes the response.
- Runs handlers on the request's thread with a pooled event loop, as on Flask and Falcon WSGI.

## Robyn JSON encoding

With `apply(app, native_json=True)` on a Robyn app, a route without middleware hands its result to Robyn when the result is a `dict` or `list`, or a value its response model dumps to one, and the route sets no `status` and the handler returns no status or headers. Robyn encodes it with orjson and sends it with `content-type: application/json`. Other results and routes with middleware use baseroute's encoding. Other frameworks ignore the option.

Robyn's encoding (as of 0.88) writes NaN, infinity, and small floats as xorjson does (see [JSON encoding](responses.md#json-encoding)), but differs from baseroute's for these values:

| Value                                        | baseroute                            | Robyn with `native_json=True` |
| -------------------------------------------- | ------------------------------------ | ----------------------------- |
| Integers below -2\*\*63 or above 2\*\*64 - 1 | encoded                              | 500 Internal Server Error     |
| Dict keys that are not strings               | converted to strings, as `json` does | 500 Internal Server Error     |
| Instances of `float` subclasses              | encoded as the float                 | 500 Internal Server Error     |

[Robyn issue #1458](https://github.com/sparckles/Robyn/issues/1458) reports publicly disclosed vulnerabilities in orjson without a fixed release (December 2026). Robyn installs it either way and uses it for its own handlers and `request.json()`; with `native_json=True`, baseroute's results also pass through it.
