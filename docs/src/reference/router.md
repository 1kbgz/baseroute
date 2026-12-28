# Router

`Router(prefix: str = "", *, middleware=(), tags=(), trailing_slash=False)`

Records routes, websocket routes, mounted ASGI apps, middleware, and included routers. Nothing is registered with a framework until `apply`, `asgi`, or `wsgi`. `middleware` takes the same values as the `middleware` method. `tags` are added before each route's own tags, on this router's routes and those of every router included in it. `trailing_slash` sets how this router's routes with the path `/` are joined to a prefix; see [Path templates](#path-templates).

| Method                                                                           | Description                                                                                                                                                                                       |
| -------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `get(path, **options)`, and likewise `post`, `put`, `patch`, `delete`, `options` | Decorators registering a handler for one method. `options` are the [route options](#route-options).                                                                                               |
| `route(path, methods=("GET",), **options)`                                       | Decorator registering a handler for several methods. Methods are `str` or `Method`.                                                                                                               |
| `websocket(path, *, middleware=(), accept=True)`                                 | Decorator registering an async websocket handler. Function middleware here receives `(ws, call_next)`. For `accept`, see [WebSocket](websockets.md).                                              |
| `middleware(mw)`                                                                 | Register a `Middleware` instance, or decorate `async def mw(request, call_next)`, for this router and every router included in it.                                                                |
| `websocket_middleware(fn)`                                                       | Decorate `async def mw(ws, call_next)` as websocket-only middleware.                                                                                                                              |
| `add_route(path, handler, methods=("GET",), **options)`                          | Non-decorator form of `route`.                                                                                                                                                                    |
| `add_websocket_route(path, handler, *, middleware=(), accept=True)`              | Non-decorator form of `websocket`.                                                                                                                                                                |
| `mount(path, app, *, middleware=())`                                             | Serve the paths under `path` with the ASGI app `app`. See [Mounted ASGI apps](#mounted-asgi-apps).                                                                                                |
| `mcp(path="/mcp", *, allowed_hosts=(), **options)`                               | Serve a new FastMCP server at `path` and return it. See [MCP](mcp.md).                                                                                                                            |
| `add_middleware(mw, *, websocket=False)`                                         | Non-decorator form of `middleware`; with `websocket=True`, a function is treated as websocket middleware.                                                                                         |
| `include(router, prefix="", *, tags=(), middleware=())`                          | Include another router's entries under `prefix`. `tags` are added to its routes after this router's tags; `middleware` runs around its routes, inside this router's middleware.                   |
| `exception_handler(key)`                                                         | Decorate `handler(request, exc)`, sync or async, to answer exceptions from this router's HTTP routes and those of routers included in it. See [Exception handlers](errors.md#exception-handlers). |
| `add_exception_handler(key, handler)`                                            | Non-decorator form of `exception_handler`.                                                                                                                                                        |
| `url_path_for(name, /, **path_params)`                                           | The path of the route named `name`, with `path_params` filled in. See [URLs for routes](#urls-for-routes).                                                                                        |
| `url_for(conn, name, /, **path_params)`                                          | The absolute URL of the route named `name` for a request or websocket, as a `URL`. See [URLs for routes](#urls-for-routes).                                                                       |
| `compile()`                                                                      | Resolve prefixes, middleware, and handler signatures. Returns `(list[CompiledRoute], list[CompiledWebSocket])`.                                                                                   |
| `compile_mounts()`                                                               | Resolve prefixes and middleware for the mounted apps. Returns `list[CompiledMount]`.                                                                                                              |
| `apply(app, *, openapi=None, native_json=False)`                                 | Register every route on `app` and return `app`. See [OpenAPI](openapi.md) for `openapi` and [Robyn JSON encoding](frameworks.md#robyn-json-encoding) for `native_json`.                           |
| `asgi(*, openapi=None)`                                                          | An ASGI app serving every route, websocket route, and mount, without a framework. See [Plain ASGI and WSGI apps](frameworks.md#plain-asgi-and-wsgi-apps).                                         |
| `wsgi(*, openapi=None)`                                                          | A WSGI app serving every route, without a framework. See [Plain ASGI and WSGI apps](frameworks.md#plain-asgi-and-wsgi-apps).                                                                      |

Decorators return the decorated function unchanged.

Errors:

- An invalid path template raises `ValueError` when the route is registered.
- A non-async websocket handler, or middleware that is neither a `Middleware` instance nor an async function, raises `TypeError` when registered.
- A handler that reads the body more than one way, such as two model parameters, raises `TypeError` from `compile` and `apply`. `FormData` and `UploadFile` parameters may be combined.
- A parameter annotated with a type that needs a validation library that is not installed raises `TypeError` from `compile` and `apply`.
- A `response_model` that pydantic cannot validate raises pydantic's `PydanticSchemaGenerationError` from `compile` and `apply`.
- The same method registered twice on one path, or the same websocket path registered twice, raises `ValueError` from `compile` and `apply`.
- A mount path with parameters raises `ValueError` when registered. A mount at `/`, or two mounts at the same path, raise `ValueError` from `compile_mounts` and `apply`.
- An exception handler key that is neither an `int` nor an `Exception` subclass raises `TypeError` when registered.
- `apply` raises `TypeError` for an app of an unsupported framework, and for a router with mounts applied to an app that is not FastAPI, Starlette, Quart, Litestar, or `falcon.asgi.App`.
- `wsgi` raises `TypeError` for a router with websocket routes or mounts.

`baseroute.apply(router, app, *, openapi=None, native_json=False)` is equivalent to `router.apply(app, openapi=openapi, native_json=native_json)`. `baseroute.asgi(router, *, openapi=None)` and `baseroute.wsgi(router, *, openapi=None)` are equivalent to `router.asgi(openapi=openapi)` and `router.wsgi(openapi=openapi)`.

## URLs for routes

A route's name is its `name` [route option](#route-options), or else its handler's `__name__`. When two routes share a name, the first one registered, counting included routers in the order they were included, has it. Websocket routes and mounted apps have no names.

`url_path_for(name, /, **path_params)` returns the route's full path, including the prefixes of the router and of every router it was included through. Each value is converted with `str` and percent-encoded; a `path` parameter keeps its `/` characters. It raises:

- `KeyError` when no route has the name;
- `ValueError` when `path_params` does not name exactly the route's path parameters, or when a value would not match its converter, including a `/` in a parameter that is not a `path` parameter.

`url_for(conn, name, /, **path_params)` returns `URL(f"{scheme}://{netloc}{root_path}{path}")` from the request or websocket's URL and `root_path`.

Names are read at the last `compile()` or `apply()`. Before either, they are worked out on every call, so routes added after an `apply` are found once the router is compiled or applied again.

## Route options

Keyword options accepted by the HTTP route decorators and `add_route`:

| Option              | Default                 | Description                                                                                                                                                                                  |
| ------------------- | ----------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `middleware`        | `()`                    | Middleware for this route only, run after router middleware.                                                                                                                                 |
| `status`            | `None`                  | Status for successful responses that do not set one. A handler returning `None` still gets 204.                                                                                              |
| `response_model`    | `None`                  | Type the return value is validated against and serialized from, as JSON. Defaults to the return annotation when that is a model type or a class that defines `__get_pydantic_core_schema__`. |
| `name`              | `None`                  | Route name, used in place of the function name for the default summary and operation ID.                                                                                                     |
| `summary`           | from the name           | Operation summary in the OpenAPI document: the name with `_` replaced by spaces, in title case.                                                                                              |
| `description`       | the docstring           | Operation description.                                                                                                                                                                       |
| `tags`              | `()`                    | Operation tags.                                                                                                                                                                              |
| `operation_id`      | `{name}{path}_{method}` | Operation ID, with non-word characters replaced by `_`. `name` is the route name, else the function name.                                                                                    |
| `deprecated`        | `False`                 | Marks the operation as deprecated.                                                                                                                                                           |
| `include_in_schema` | `True`                  | When `False`, the route is left out of the OpenAPI document.                                                                                                                                 |
| `responses`         | `{}`                    | Extra responses by status code. A value is a response object (a `model` key becomes its JSON content) or a type for the JSON content.                                                        |
| `openapi_extra`     | `None`                  | Mapping merged into the generated operation, as in FastAPI: mappings are merged key by key, lists are extended, and other values replace the generated ones.                                 |

Model types are pydantic models, dataclasses, `TypedDict`s (from `typing_extensions` before Python 3.12, as pydantic requires), msgspec `Struct`s, and `dict`, `list`, `tuple`, and `set` (with or without type arguments), including unions of these with `None`.

## Mounted ASGI apps

`mount(path, app, *, middleware=())` serves every request and websocket whose path starts with `path` followed by `/` with `app`, an ASGI 3 application such as a Starlette `StaticFiles`, a Starlette `Router`, or another framework's app. The middleware that runs for a mount is the middleware a route registered in the same place would get, followed by `middleware`.

For an HTTP request, the middleware's `http` method receives a `Request` read from the ASGI scope. `call_next(request)` starts `app` with the original scope, `receive`, and `send`, and returns once `app` sends `http.response.start`:

- The returned response has the app's `status` and `headers`. Middleware can change both, and add cookies, before returning it. The app's body is then sent to the client as the app produces it, without buffering.
- Reading the returned response's `body` raises `RuntimeError`. Middleware cannot read or replace the body of a mounted app's response.
- Middleware that returns a different response, or raises `HTTPException`, sends that response instead. `app` is cancelled.
- A body read by middleware with `await request.body()` is passed to `app` again. A body read with `request.stream()` or `request.form()` is not, and `app` receives an empty body.

For a websocket, the middleware's `websocket` method receives a `WebSocket` read from the scope, before the connection is accepted. `call_next(ws)` runs `app` with the original scope, `receive`, and `send`, so `app` accepts the connection. The middleware can read the connection's URL, headers, query, cookies, and client, and refuse it by raising `WebSocketException` or `HTTPException` (closed as on routes) or by returning without calling `call_next` (closed with 1000). It cannot send or receive messages.

`app` gets a copy of the scope with `path` appended to `root_path`, as Starlette's `Mount` gives it: `path` keeps the full request path, and `app_root_path` is set to the original `root_path` if not already present. Lifespan events are not sent to mounted apps. A mount without middleware passes requests to `app` directly.

On FastAPI and Starlette, each mount is a Starlette `Mount` added to `app.router.routes` before the router's routes, so the app's own Starlette middleware also runs for it. On Quart, Litestar, and `falcon.asgi.App`, mounts are matched before the framework's routing: through `app.asgi_app` on Quart and `app.asgi_handler` on Litestar, and by changing the Falcon app's class to a subclass with its own `__call__`. The framework's own middleware does not run for mounted apps there.

Mounted apps are not part of the [OpenAPI](openapi.md) document.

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

Prefixes from `Router(prefix=...)` and `include(..., prefix=...)` are joined with the route path. A trailing `/` on a prefix is ignored. A route path of `/` resolves to the prefix itself (`/last`), or, on a router created with `trailing_slash=True`, to the prefix followed by `/` (`/last/`), as in FastAPI. Without a prefix it is `/` either way.

A request whose path differs from a route's only by a trailing slash is handled by the framework:

| Framework                                | Route `/last/`, request `/last` | Route `/last`, request `/last/` |
| ---------------------------------------- | ------------------------------- | ------------------------------- |
| FastAPI, Starlette                       | 307 redirect to `/last/`        | 307 redirect to `/last`         |
| Flask, Quart                             | 308 redirect to `/last/`        | 404                             |
| Robyn, Litestar                          | matches the route               | matches the route               |
| Tornado, Falcon (WSGI and ASGI), aiohttp | 404                             | 404                             |

### PathPattern

`PathPattern(template: str)`, implemented in Rust.

| Member            | Description                                                                                                                           |
| ----------------- | ------------------------------------------------------------------------------------------------------------------------------------- |
| `template`        | The template string.                                                                                                                  |
| `params`          | List of `(name, converter)` tuples in path order.                                                                                     |
| `render(dialect)` | The template in a framework's syntax. Dialects: `starlette`, `fastapi`, `falcon`, `flask`, `tornado`, `robyn`, `aiohttp`, `litestar`. |
| `convert(raw)`    | Convert a mapping of raw parameter strings to typed values. Returns `None` if any value is missing or invalid.                        |
