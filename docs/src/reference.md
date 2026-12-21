# API reference

Everything listed here is importable from the top-level `baseroute` package.

## Router

`Router(prefix: str = "")`

Records routes, websocket routes, middleware, and included routers. Nothing is registered with a framework until `apply`.

| Method                                                                                 | Description                                                                                                     |
| -------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------- |
| `get(path)`, `post(path)`, `put(path)`, `patch(path)`, `delete(path)`, `options(path)` | Decorators registering a handler for one method.                                                                |
| `route(path, methods=("GET",))`                                                        | Decorator registering a handler for several methods. Methods are `str` or `Method`.                             |
| `websocket(path)`                                                                      | Decorator registering an async websocket handler.                                                               |
| `middleware(fn)`                                                                       | Decorator registering async middleware for this router and every router included in it.                         |
| `add_route(path, handler, methods=("GET",))`                                           | Non-decorator form of `route`.                                                                                  |
| `add_websocket_route(path, handler)`                                                   | Non-decorator form of `websocket`.                                                                              |
| `add_middleware(fn)`                                                                   | Non-decorator form of `middleware`.                                                                             |
| `include(router, prefix="")`                                                           | Include another router's entries under `prefix`.                                                                |
| `compile()`                                                                            | Resolve prefixes, middleware, and handler signatures. Returns `(list[CompiledRoute], list[CompiledWebSocket])`. |
| `apply(app)`                                                                           | Register every route on `app` and return `app`.                                                                 |

Decorators return the decorated function unchanged.

Errors:

- An invalid path template raises `ValueError` when the route is registered.
- A non-async websocket handler or middleware raises `TypeError` when registered.
- The same method registered twice on one path, or the same websocket path registered twice, raises `ValueError` from `compile` and `apply`.
- `apply` raises `TypeError` for an app of an unsupported framework.

`baseroute.apply(router, app)` is equivalent to `router.apply(app)`.

### Middleware

Middleware has the signature `async def middleware(request: Request, call_next) -> Any`. `await call_next(request)` runs the next middleware or the handler and returns a `Response`. The return value is converted like a handler's return value.

Order: middleware of an outer router runs before middleware of routers included in it. Within one router, the first registered runs outermost. Middleware runs for HTTP routes only. It does not run when a path parameter fails conversion.

## Path templates

Paths start with `/`. A segment written as `{name}` or `{name:converter}` is a parameter. A parameter must fill a whole segment, and names must be unique Python identifiers.

| Converter       | Matches                                                | Python value |
| --------------- | ------------------------------------------------------ | ------------ |
| `str` (default) | one non-empty segment                                  | `str`        |
| `int`           | ASCII digits, within the signed 64-bit range           | `int`        |
| `float`         | digits with an optional `.digits` fraction             | `float`      |
| `uuid`          | 8-4-4-4-12 hexadecimal                                 | `uuid.UUID`  |
| `path`          | the rest of the path, including `/`; last segment only | `str`        |

A value that fails conversion produces a 404 response (HTTP) or a close with code 1008 (websocket).

Prefixes from `Router(prefix=...)` and `include(..., prefix=...)` are joined with the route path. A trailing `/` on a prefix is ignored, and a route path of `/` resolves to the prefix itself.

### PathPattern

`PathPattern(template: str)`, implemented in Rust.

| Member            | Description                                                                                                    |
| ----------------- | -------------------------------------------------------------------------------------------------------------- |
| `template`        | The template string.                                                                                           |
| `params`          | List of `(name, converter)` tuples in path order.                                                              |
| `render(dialect)` | The template in a framework's syntax. Dialects: `starlette`, `fastapi`, `falcon`, `flask`, `tornado`, `robyn`. |
| `convert(raw)`    | Convert a mapping of raw parameter strings to typed values. Returns `None` if any value is missing or invalid. |

## Handlers

A handler is a sync or async function. Each parameter is filled from the first source that applies:

| Parameter                                                       | Value                                          |
| --------------------------------------------------------------- | ---------------------------------------------- |
| annotated `Request`, or named `request`                         | the request                                    |
| name matches a path parameter                                   | the converted path value                       |
| annotated `bytes`                                               | `await request.body()`                         |
| annotated `dict` or `list` (including `dict[...]`, `list[...]`) | `await request.json()`; invalid JSON gives 400 |
| annotated `FormData`                                            | `await request.form()`                         |
| annotated `UploadFile`                                          | the file in the form field of the same name    |
| any other                                                       | the query parameter of the same name           |

Query parameters annotated `int`, `float`, or `bool` are converted; `bool` accepts `1/0`, `true/false`, `yes/no`, `on/off`. `X | None` is treated as `X`. A parameter without a value uses its default; with no default the response is 400.

Websocket handlers must be async. Their parameters are filled the same way, except that the connection is a parameter annotated `WebSocket` or named `websocket` or `ws`, and body sources do not apply.

### Return values

| Returned value                      | Response                                      |
| ----------------------------------- | --------------------------------------------- |
| `Response` or a subclass            | sent as is                                    |
| `None`                              | 204 with an empty body                        |
| `dict`, `list`, or other JSON value | `JSONResponse`                                |
| `str`                               | `PlainTextResponse`                           |
| `bytes`, `bytearray`, `memoryview`  | `Response` with `application/octet-stream`    |
| `(body, status)`                    | `body` converted as above, with `status`      |
| `(body, status, headers)`           | as above, with each header in the mapping set |

## Request

`Request(method, url, *, path_params=None, headers=(), client=None, body=b"", stream=None, form=None, native=None)`

Backends construct requests; handlers receive them.

| Member        | Type                      | Description                                                                                                                     |
| ------------- | ------------------------- | ------------------------------------------------------------------------------------------------------------------------------- |
| `method`      | `str`                     | Upper-case method.                                                                                                              |
| `url`         | `URL`                     | Full URL as received.                                                                                                           |
| `path`        | `str`                     | `url.path`.                                                                                                                     |
| `query`       | `QueryParams`             | Parsed from `url.query`.                                                                                                        |
| `path_params` | `dict[str, Any]`          | Converted path parameters.                                                                                                      |
| `headers`     | `Headers`                 | Request headers.                                                                                                                |
| `cookies`     | `dict[str, str]`          | Parsed from every `Cookie` header.                                                                                              |
| `client`      | `Address \| None`         | Peer address, when the framework reports it.                                                                                    |
| `state`       | `dict[str, Any]`          | Per-request storage for middleware and handlers.                                                                                |
| `native`      | `Any`                     | The framework's own request object.                                                                                             |
| `stream()`    | async iterator of `bytes` | Body chunks. Raises `RuntimeError` if the body was already streamed.                                                            |
| `body()`      | coroutine → `bytes`       | The whole body, cached after the first read.                                                                                    |
| `text()`      | coroutine → `str`         | The body decoded as UTF-8.                                                                                                      |
| `json()`      | coroutine → `Any`         | The body decoded as JSON; an empty body gives `None`.                                                                           |
| `form()`      | coroutine → `FormData`    | The parsed form, cached. Raises `UnsupportedMediaType` for other content types and `BadRequest` for malformed multipart bodies. |

## Responses

| Class                                                                          | Description                                                                                                                                                               |
| ------------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `Response(content=b"", status=200, headers=None, media_type=None)`             | `str` content is UTF-8 encoded. No content type is set unless `media_type` is given.                                                                                      |
| `PlainTextResponse(content, status=200, headers=None)`                         | `text/plain; charset=utf-8`.                                                                                                                                              |
| `HTMLResponse(content, status=200, headers=None)`                              | `text/html; charset=utf-8`.                                                                                                                                               |
| `JSONResponse(content, status=200, headers=None)`                              | Compact JSON, UTF-8, `application/json`.                                                                                                                                  |
| `RedirectResponse(url, status=307, headers=None)`                              | Sets `location` (percent-encoded).                                                                                                                                        |
| `StreamingResponse(content, status=200, headers=None, media_type=None)`        | `content` is a sync or async iterable of `str` or `bytes`.                                                                                                                |
| `FileResponse(path, status=200, headers=None, media_type=None, filename=None)` | Streams the file in 64 KiB chunks and sets `content-length`. `filename` sets an attachment `content-disposition`. The media type is guessed from the name when not given. |
| `EventSourceResponse(content, status=200, headers=None)`                       | `text/event-stream` with `cache-control: no-cache` and `x-accel-buffering: no`. Items are `ServerSentEvent`s or values used as event data.                                |

Every response has `status: int`, `headers: Headers`, and `body: bytes` (empty for streaming responses). Streaming responses also have `body_iterator()`, an async generator of `bytes`.

`Response.set_cookie(key, value="", *, max_age=None, expires=None, path="/", domain=None, secure=False, httponly=False, samesite="lax")` adds a `set-cookie` header. `expires` is a timezone-aware `datetime` or seconds from now. `samesite` is `"lax"`, `"strict"`, `"none"`, or `None` to omit it.

`Response.delete_cookie(key, *, path="/", domain=None)` adds a `set-cookie` header that expires the cookie.

### ServerSentEvent

`ServerSentEvent(data=None, event=None, id=None, retry=None, comment=None)`, a dataclass. `encode()` returns the event in wire format. Non-string `data` is encoded as JSON, and multi-line data is split into several `data:` lines.

## WebSocket

| Member                                                                                   | Description                                                   |
| ---------------------------------------------------------------------------------------- | ------------------------------------------------------------- |
| `url`, `path`, `query`, `path_params`, `headers`, `cookies`, `client`, `state`, `native` | As on `Request`.                                              |
| `receive()`                                                                              | Next message as `str` (text frame) or `bytes` (binary frame). |
| `receive_text()`, `receive_bytes()`, `receive_json()`                                    | Next message converted.                                       |
| `send(data)`                                                                             | Send `str` as a text frame or `bytes` as a binary frame.      |
| `send_text(data)`, `send_bytes(data)`, `send_json(data)`                                 | Send a typed frame. `send_json` sends text.                   |
| `close(code=1000, reason="")`                                                            | Close the connection. Further calls do nothing.               |
| `closed`                                                                                 | `True` after `close` or a disconnect.                         |
| `async for message in ws`                                                                | Iterate over incoming messages until the client disconnects.  |

The connection is accepted before the handler is called and closed with 1000 after it returns. Receives and sends after the client has disconnected raise `WebSocketDisconnect`. If the handler raises `WebSocketException`, the connection is closed with its code and reason. A missing required query parameter closes the connection with 1008 before it is accepted.

## Data structures

| Class                                                                            | Description                                                                                                                                                                                                     |
| -------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `URL(str)`                                                                       | A `str` with `scheme`, `netloc`, `hostname`, `port`, `path`, `query`, and `fragment` properties.                                                                                                                |
| `Address(host, port=None)`                                                       | Named tuple for a peer address.                                                                                                                                                                                 |
| `QueryParams(items)`                                                             | Read-only ordered multi-value mapping. `items` is a query string, a mapping, or `(key, value)` pairs. `q[key]` returns the first value; `getall(key)` returns all; `multi_items()` returns every pair.          |
| `Headers(items)`                                                                 | Like `QueryParams` with case-insensitive keys. `h[key] = value` replaces every value for the key; `add(key, value)` appends; `del h[key]` removes all.                                                          |
| `FormData(items)`                                                                | Like `QueryParams`, with `str` values for fields and `UploadFile` values for files. `await close()` closes every file.                                                                                          |
| `UploadFile(filename, *, content_type="application/octet-stream", headers=None)` | An uploaded file spooled to disk above 1 MiB. Attributes: `filename`, `content_type`, `headers`, `size`, `file` (binary file object). Async methods: `read(size=-1)`, `write(data)`, `seek(offset)`, `close()`. |

## Exceptions

`HTTPException(status=None, detail=None, headers=None)` produces an error response when raised from a handler or middleware. A `str` detail is sent as text, other values as JSON, and the default detail is the status phrase. `to_response()` returns the response.

Subclasses take `(detail=None, headers=None)`:

| Class                  | Status |
| ---------------------- | ------ |
| `BadRequest`           | 400    |
| `Unauthorized`         | 401    |
| `Forbidden`            | 403    |
| `NotFound`             | 404    |
| `MethodNotAllowed`     | 405    |
| `NotAcceptable`        | 406    |
| `Conflict`             | 409    |
| `Gone`                 | 410    |
| `PayloadTooLarge`      | 413    |
| `UnsupportedMediaType` | 415    |
| `UnprocessableContent` | 422    |
| `TooManyRequests`      | 429    |
| `InternalServerError`  | 500    |
| `BadGateway`           | 502    |
| `ServiceUnavailable`   | 503    |
| `GatewayTimeout`       | 504    |

`WebSocketException(code=1008, reason="")`: raised from a websocket handler, closes the connection with `code` and `reason`.

`WebSocketDisconnect(code=1000, reason="")`: raised by websocket receives and sends after the client disconnects.

Exceptions of other types propagate to the framework, which handles them as unhandled errors.

## Status enums

| Name             | Description                                                                                                                                                                                                                                                                                                                                                                |
| ---------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `HTTPStatus`     | Re-export of `http.HTTPStatus`.                                                                                                                                                                                                                                                                                                                                            |
| `Method`         | `StrEnum` of `GET`, `HEAD`, `POST`, `PUT`, `PATCH`, `DELETE`, `OPTIONS`, `TRACE`, `CONNECT`.                                                                                                                                                                                                                                                                               |
| `WebSocketClose` | `IntEnum` of close codes: `NORMAL` (1000), `GOING_AWAY` (1001), `PROTOCOL_ERROR` (1002), `UNSUPPORTED_DATA` (1003), `NO_STATUS` (1005), `ABNORMAL` (1006), `INVALID_PAYLOAD` (1007), `POLICY_VIOLATION` (1008), `MESSAGE_TOO_BIG` (1009), `MANDATORY_EXTENSION` (1010), `INTERNAL_ERROR` (1011), `SERVICE_RESTART` (1012), `TRY_AGAIN_LATER` (1013), `BAD_GATEWAY` (1014). |

## Framework support

`apply` chooses a backend from the app's class or its base classes.

| App class                                             | HTTP | Websockets                                       | Request body        | Client port |
| ----------------------------------------------------- | ---- | ------------------------------------------------ | ------------------- | ----------- |
| `fastapi.FastAPI`, `starlette.applications.Starlette` | yes  | yes                                              | streamed            | yes         |
| `flask.Flask`                                         | yes  | with `flask-sock`                                | streamed            | yes         |
| `tornado.web.Application`                             | yes  | yes                                              | buffered by Tornado | no          |
| `robyn.Robyn`                                         | yes  | without path parameters, close codes, or headers | buffered by Robyn   | no          |
| `falcon.App`                                          | yes  | no                                               | streamed            | yes         |
| `falcon.asgi.App`                                     | yes  | yes                                              | streamed            | yes         |

Robyn parses multipart bodies itself: `FormData` keys uploaded files by filename instead of field name, with content type `application/octet-stream`.

Each route path becomes one native route that dispatches by method. HEAD requests use the GET handler when no HEAD handler is registered, except on Robyn. The framework rejects methods not registered on a path, usually with 405.
