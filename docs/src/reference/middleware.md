# Middleware

`Middleware` is the base class for middleware objects. Subclasses override either or both methods:

| Method                                          | Description                                                                                                                                                                            |
| ----------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `async http(request, call_next) -> Any`         | `await call_next(request)` runs the rest of the chain and returns a `Response`. The return value is converted like a handler's. The default passes through.                            |
| `async websocket(ws, call_next) -> None`        | Runs before the connection is accepted. `await call_next(ws)` accepts the connection, unless the route has `accept=False`, and runs the handler. The default passes through.           |
| `preflight` (class attribute, default `False`)  | When `True`, every path whose middleware includes this one gets an `OPTIONS` route if it has none. That route responds 204 with an `allow` header unless the middleware answers first. |
| `openapi_security() -> (schemes, requirements)` | OpenAPI security schemes by name, and a list of alternative security requirements for routes behind this middleware. The default, `({}, [])`, adds nothing.                            |

An async function registered with `middleware` becomes HTTP-only middleware; one registered with `websocket_middleware` becomes websocket-only middleware.

Order: middleware of an outer router runs before middleware of routers included in it, and router middleware runs before route middleware. Within one list, the first runs outermost. Middleware does not run when a path parameter fails conversion.

Raising `HTTPException` in HTTP middleware produces its error response. In websocket middleware, `WebSocketException` closes the connection with its code and reason, and `HTTPException` closes it with 1008 and the exception's detail.

## MaxBodySize

`MaxBodySize(max_size)`

A `Middleware` that sets `request.max_body_size` to `max_size`, in bytes, so reading a larger body raises `PayloadTooLarge` (413) with the plain-text detail `request body is larger than {max_size} bytes`. A negative `max_size` raises `ValueError`. Websockets are not affected.

The limit is checked when the body is read, through `stream()`, `body()`, `text()`, `json()`, `form()`, or a body parameter:

| Body                                             | Check                                                                        |
| ------------------------------------------------ | ---------------------------------------------------------------------------- |
| with a `Content-Length` header                   | refused before any of it is read when the length is over the limit           |
| without one, streamed                            | counted as it arrives, and refused at the chunk that takes it over the limit |
| already read by the framework (Tornado, Robyn)   | its length                                                                   |
| a multipart form parsed by the framework (Robyn) | the `Content-Length` header                                                  |

A body of exactly `max_size` bytes is accepted. A request whose body is never read is not refused. Each `MaxBodySize` overwrites the limit set by the ones outside it, so on a route under several the innermost applies, whether it is larger or smaller.

The framework's own limit applies first: Quart refuses bodies over `MAX_CONTENT_LENGTH` (16 MiB by default), Litestar over `request_max_body_size` (10 MB), and Tornado over `max_body_size` (100 MB), each with its own 413 response. Tornado and Robyn read the whole body before baseroute sees it, so on them `MaxBodySize` sets the response but cannot limit memory; their own limits do.

## CORS

`CORS(allow_origins=(), *, allow_origin_regex=None, allow_methods=("GET",), allow_headers=(), allow_credentials=False, expose_headers=(), max_age=600)`

A `Middleware` with `preflight = True`. `"*"` in `allow_origins`, `allow_methods`, or `allow_headers` allows any value. `allow_origin_regex` must match the whole origin.

| Request                                                                 | Behavior                                                                                                                                                                                                                |
| ----------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| No `origin` header                                                      | Passed through unchanged.                                                                                                                                                                                               |
| `OPTIONS` with `origin` and `access-control-request-method` (preflight) | 200 with `access-control-allow-origin`, `-allow-methods`, `-allow-headers` (when headers were requested), and `-max-age`; 400 `Disallowed CORS <origin, method, headers>` if any check fails. The handler does not run. |
| Any other request with `origin`                                         | Handled normally; if the origin is allowed, `access-control-allow-origin` and `access-control-expose-headers` (when configured) are added.                                                                              |

`access-control-allow-origin` is `*` when any origin is allowed and credentials are not; otherwise it echoes the request origin and `vary: Origin` is added. `allow_credentials=True` adds `access-control-allow-credentials: true`.
