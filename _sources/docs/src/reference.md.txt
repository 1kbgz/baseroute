# API reference

Everything listed here is importable from the top-level `baseroute` package.

## Router

`Router(prefix: str = "", *, middleware=(), tags=(), trailing_slash=False)`

Records routes, websocket routes, mounted ASGI apps, middleware, and included routers. Nothing is registered with a framework until `apply`, `asgi`, or `wsgi`. `middleware` takes the same values as the `middleware` method. `tags` are added before each route's own tags, on this router's routes and those of every router included in it. `trailing_slash` sets how this router's routes with the path `/` are joined to a prefix; see [Path templates](#path-templates).

| Method                                                                           | Description                                                                                                                                                                              |
| -------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `get(path, **options)`, and likewise `post`, `put`, `patch`, `delete`, `options` | Decorators registering a handler for one method. `options` are the [route options](#route-options).                                                                                      |
| `route(path, methods=("GET",), **options)`                                       | Decorator registering a handler for several methods. Methods are `str` or `Method`.                                                                                                      |
| `websocket(path, *, middleware=(), accept=True)`                                 | Decorator registering an async websocket handler. Function middleware here receives `(ws, call_next)`. For `accept`, see [WebSocket](#websocket).                                        |
| `middleware(mw)`                                                                 | Register a `Middleware` instance, or decorate `async def mw(request, call_next)`, for this router and every router included in it.                                                       |
| `websocket_middleware(fn)`                                                       | Decorate `async def mw(ws, call_next)` as websocket-only middleware.                                                                                                                     |
| `add_route(path, handler, methods=("GET",), **options)`                          | Non-decorator form of `route`.                                                                                                                                                           |
| `add_websocket_route(path, handler, *, middleware=(), accept=True)`              | Non-decorator form of `websocket`.                                                                                                                                                       |
| `mount(path, app, *, middleware=())`                                             | Serve the paths under `path` with the ASGI app `app`. See [Mounted ASGI apps](#mounted-asgi-apps).                                                                                       |
| `add_middleware(mw, *, websocket=False)`                                         | Non-decorator form of `middleware`; with `websocket=True`, a function is treated as websocket middleware.                                                                                |
| `include(router, prefix="", *, tags=(), middleware=())`                          | Include another router's entries under `prefix`. `tags` are added to its routes after this router's tags; `middleware` runs around its routes, inside this router's middleware.          |
| `exception_handler(key)`                                                         | Decorate `handler(request, exc)`, sync or async, to answer exceptions from this router's HTTP routes and those of routers included in it. See [Exception handlers](#exception-handlers). |
| `add_exception_handler(key, handler)`                                            | Non-decorator form of `exception_handler`.                                                                                                                                               |
| `url_path_for(name, /, **path_params)`                                           | The path of the route named `name`, with `path_params` filled in. See [URLs for routes](#urls-for-routes).                                                                               |
| `url_for(conn, name, /, **path_params)`                                          | The absolute URL of the route named `name` for a request or websocket, as a `URL`. See [URLs for routes](#urls-for-routes).                                                              |
| `compile()`                                                                      | Resolve prefixes, middleware, and handler signatures. Returns `(list[CompiledRoute], list[CompiledWebSocket])`.                                                                          |
| `compile_mounts()`                                                               | Resolve prefixes and middleware for the mounted apps. Returns `list[CompiledMount]`.                                                                                                     |
| `apply(app, *, openapi=None, native_json=False)`                                 | Register every route on `app` and return `app`. See [OpenAPI](#openapi) for `openapi` and [Robyn's JSON encoding](#robyns-json-encoding) for `native_json`.                              |
| `asgi(*, openapi=None)`                                                          | An ASGI app serving every route, websocket route, and mount, without a framework. See [Plain ASGI and WSGI apps](#plain-asgi-and-wsgi-apps).                                             |
| `wsgi(*, openapi=None)`                                                          | A WSGI app serving every route, without a framework. See [Plain ASGI and WSGI apps](#plain-asgi-and-wsgi-apps).                                                                          |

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

### URLs for routes

A route's name is its `name` [route option](#route-options), or else its handler's `__name__`. When two routes share a name, the first one registered, counting included routers in the order they were included, has it. Websocket routes and mounted apps have no names.

`url_path_for(name, /, **path_params)` returns the route's full path, including the prefixes of the router and of every router it was included through. Each value is converted with `str` and percent-encoded; a `path` parameter keeps its `/` characters. It raises:

- `KeyError` when no route has the name;
- `ValueError` when `path_params` does not name exactly the route's path parameters, or when a value would not match its converter, including a `/` in a parameter that is not a `path` parameter.

`url_for(conn, name, /, **path_params)` returns `URL(f"{scheme}://{netloc}{root_path}{path}")` from the request or websocket's URL and `root_path`.

Names are read at the last `compile()` or `apply()`. Before either, they are worked out on every call, so routes added after an `apply` are found once the router is compiled or applied again.

### Route options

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

### Middleware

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

### Mounted ASGI apps

`mount(path, app, *, middleware=())` serves every request and websocket whose path starts with `path` followed by `/` with `app`, an ASGI 3 application such as a Starlette `StaticFiles`, a Starlette `Router`, or another framework's app. The middleware that runs for a mount is the middleware a route registered in the same place would get, followed by `middleware`.

For an HTTP request, the middleware's `http` method receives a `Request` read from the ASGI scope. `call_next(request)` starts `app` with the original scope, `receive`, and `send`, and returns once `app` sends `http.response.start`:

- The returned response has the app's `status` and `headers`. Middleware can change both, and add cookies, before returning it. The app's body is then sent to the client as the app produces it, without buffering.
- Reading the returned response's `body` raises `RuntimeError`. Middleware cannot read or replace the body of a mounted app's response.
- Middleware that returns a different response, or raises `HTTPException`, sends that response instead. `app` is cancelled.
- A body read by middleware with `await request.body()` is passed to `app` again. A body read with `request.stream()` or `request.form()` is not, and `app` receives an empty body.

For a websocket, the middleware's `websocket` method receives a `WebSocket` read from the scope, before the connection is accepted. `call_next(ws)` runs `app` with the original scope, `receive`, and `send`, so `app` accepts the connection. The middleware can read the connection's URL, headers, query, cookies, and client, and refuse it by raising `WebSocketException` or `HTTPException` (closed as on routes) or by returning without calling `call_next` (closed with 1000). It cannot send or receive messages.

`app` gets a copy of the scope with `path` appended to `root_path`, as Starlette's `Mount` gives it: `path` keeps the full request path, and `app_root_path` is set to the original `root_path` if not already present. Lifespan events are not sent to mounted apps. A mount without middleware passes requests to `app` directly.

On FastAPI and Starlette, each mount is a Starlette `Mount` added to `app.router.routes` before the router's routes, so the app's own Starlette middleware also runs for it. On Quart, Litestar, and `falcon.asgi.App`, mounts are matched before the framework's routing: through `app.asgi_app` on Quart and `app.asgi_handler` on Litestar, and by changing the Falcon app's class to a subclass with its own `__call__`. The framework's own middleware does not run for mounted apps there.

Mounted apps are not part of the [OpenAPI](#openapi) document.

### MaxBodySize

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

### CORS

`CORS(allow_origins=(), *, allow_origin_regex=None, allow_methods=("GET",), allow_headers=(), allow_credentials=False, expose_headers=(), max_age=600)`

A `Middleware` with `preflight = True`. `"*"` in `allow_origins`, `allow_methods`, or `allow_headers` allows any value. `allow_origin_regex` must match the whole origin.

| Request                                                                 | Behavior                                                                                                                                                                                                                |
| ----------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| No `origin` header                                                      | Passed through unchanged.                                                                                                                                                                                               |
| `OPTIONS` with `origin` and `access-control-request-method` (preflight) | 200 with `access-control-allow-origin`, `-allow-methods`, `-allow-headers` (when headers were requested), and `-max-age`; 400 `Disallowed CORS <origin, method, headers>` if any check fails. The handler does not run. |
| Any other request with `origin`                                         | Handled normally; if the origin is allowed, `access-control-allow-origin` and `access-control-expose-headers` (when configured) are added.                                                                              |

`access-control-allow-origin` is `*` when any origin is allowed and credentials are not; otherwise it echoes the request origin and `vary: Origin` is added. `allow_credentials=True` adds `access-control-allow-credentials: true`.

## Authentication

The middleware below set `identity` on the connection, check HTTP requests and websockets alike, and describe themselves to the [OpenAPI](#openapi) document. A failed websocket check closes the connection with 1008 and the error detail as the reason, before the connection is accepted.

### APIKey

`APIKey(keys=(), *, verify=None, header="x-api-key", query="api_key", cookie=None, authorization="ApiKey", required=True, scheme_name="APIKey")`

| Parameter                   | Description                                                                                                                                                                                                                                                        |
| --------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `keys`                      | Valid keys: an iterable of keys, or a mapping of key to subject.                                                                                                                                                                                                   |
| `verify`                    | Called with the key instead of checking `keys`; sync or async. A sync `verify` runs where a sync handler would (see [Handlers](#handlers)). Returns an `Identity`, a subject `str`, `True` for a valid key without a subject, or a false value for an invalid key. |
| `authorization`             | Scheme read from `Authorization: <scheme> <key>`, compared without case.                                                                                                                                                                                           |
| `header`, `query`, `cookie` | Names of the header, query parameter, and cookie holding the key.                                                                                                                                                                                                  |
| `required`                  | When `False`, a connection without a key passes with `identity` unchanged. An invalid key is still rejected.                                                                                                                                                       |
| `scheme_name`               | Prefix of the OpenAPI security scheme names.                                                                                                                                                                                                                       |

Exactly one of `keys` and `verify` must be given, otherwise `TypeError`. Set a source to `None` to stop reading it. Sources are read in the order `authorization`, `header`, `query`, `cookie`, and the first one present is used. Keys in `keys` are compared by SHA-256 digest.

The identity has `scheme="apiKey"` and, for `keys`, the mapped subject or `None`.

| Condition             | Response              |
| --------------------- | --------------------- |
| No key and `required` | 401 `missing API key` |
| Key not valid         | 401 `invalid API key` |

401 responses carry `WWW-Authenticate: <authorization>` when `authorization` is set.

OpenAPI: one `apiKey` scheme per enabled source, named `<scheme_name>Authorization`, `<scheme_name>Header`, `<scheme_name>Query`, and `<scheme_name>Cookie`. Each is an alternative requirement; with `required=False` an empty requirement is added too.

### BasicAuth

`BasicAuth(users=None, *, verify=None, realm="baseroute", required=True, scheme_name="BasicAuth")`

| Parameter     | Description                                                                                                                                                                                                                                                                     |
| ------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `users`       | Mapping of user name to password.                                                                                                                                                                                                                                               |
| `verify`      | Called with the user name and password instead of checking `users`; sync or async. A sync `verify` runs where a sync handler would (see [Handlers](#handlers)). Returns an `Identity`, a subject `str`, `True` to use the user name as the subject, or a false value to refuse. |
| `realm`       | Realm sent in the `WWW-Authenticate` challenge.                                                                                                                                                                                                                                 |
| `required`    | When `False`, a connection without credentials passes with `identity` unchanged. Invalid credentials are still rejected.                                                                                                                                                        |
| `scheme_name` | Name of the OpenAPI security scheme.                                                                                                                                                                                                                                            |

Exactly one of `users` and `verify` must be given, otherwise `TypeError`. Credentials are read from `Authorization: Basic <base64 of name:password>`, with the scheme compared without case, and decoded as UTF-8. The password is everything after the first colon. Passwords in `users` are compared by SHA-256 digest in constant time.

The identity has `scheme="basic"` and the user name as subject, unless `verify` returns another subject or an `Identity`.

| Condition                                              | Response                            |
| ------------------------------------------------------ | ----------------------------------- |
| No Basic credentials and `required`                    | 401 `missing Basic credentials`     |
| Not base64, not UTF-8, or no colon                     | 401 `malformed Basic credentials`   |
| Unknown user, wrong password, or `verify` refuses them | 401 `invalid user name or password` |

401 responses carry `WWW-Authenticate: Basic realm="<realm>", charset="UTF-8"`, which makes browsers ask for a user name and password.

OpenAPI: one `http` scheme with `scheme: basic`, named `scheme_name`; with `required=False` an empty requirement is added too.

### OAuthBearer

`OAuthBearer(*, issuer=None, audience=None, key=None, algorithms=("RS256",), jwks_url=None, metadata_url=None, introspection_url=None, client_id=None, client_secret=None, required=True, leeway=30, cache_seconds=300, timeout=5, websocket_query="access_token", scheme_name="OAuth", openapi_scheme=None)`

Requires the `oauth` extra (PyJWT and httpx2). At least one of `key`, `jwks_url`, `issuer`, and `introspection_url` must be given, otherwise `TypeError`.

| Parameter                    | Description                                                                                                      |
| ---------------------------- | ---------------------------------------------------------------------------------------------------------------- |
| `issuer`                     | Expected `iss` claim. Also sets `metadata_url` when that is not given.                                           |
| `audience`                   | Expected `aud`: a string, or a sequence of which the token must contain one. Not checked when `None`.            |
| `key`                        | Verification key for JWTs (a shared secret or public key in a form PyJWT accepts). Skips fetching keys.          |
| `algorithms`                 | Accepted JWT signing algorithms.                                                                                 |
| `jwks_url`                   | URL of the JSON Web Key Set. Defaults to `jwks_uri` from the metadata document.                                  |
| `metadata_url`               | Discovery document URL. Defaults to `<issuer>/.well-known/openid-configuration`.                                 |
| `introspection_url`          | RFC 7662 introspection endpoint. When set, every token is introspected instead of decoded.                       |
| `client_id`, `client_secret` | HTTP Basic credentials for the introspection endpoint.                                                           |
| `required`                   | When `False`, a connection without a token passes with `identity` unchanged. An invalid token is still rejected. |
| `leeway`                     | Seconds of clock skew allowed for `exp`, `nbf`, and `iat`.                                                       |
| `cache_seconds`              | How long fetched keys and introspection results are reused.                                                      |
| `timeout`                    | Seconds before a request to the authorization server fails.                                                      |
| `websocket_query`            | Query parameter read for the token on websockets when no `Authorization` header is present. `None` turns it off. |
| `scheme_name`                | Name of the OpenAPI security scheme.                                                                             |
| `openapi_scheme`             | OpenAPI security scheme object to publish instead of the default.                                                |

Tokens are read from `Authorization: Bearer <token>`, the scheme compared without case.

JWTs must carry `exp`. They are checked for signature, algorithm, expiry, not-before, issuer, and audience. The signing key is chosen by the token's `kid` header, or is the only key in the set when the token has no `kid`. Keys are fetched on first use and again after `cache_seconds`. A token naming an unknown `kid` causes a refetch, at most once every 30 seconds.

Introspected tokens must have `"active": true`. `iss` and `aud`, when present in the answer, must match `issuer` and `audience`. Results are cached per token until `exp` or for `cache_seconds`, whichever is sooner, for up to 1024 tokens.

The identity has `scheme="bearer"`, `subject` from `sub`, `claims` with every claim, and `scopes` from `scope` (space-separated) or `scp` (a list).

| Condition                                                   | Response                                                                       |
| ----------------------------------------------------------- | ------------------------------------------------------------------------------ |
| No token and `required`                                     | 401, `WWW-Authenticate: Bearer`                                                |
| Token fails a check                                         | 401, `WWW-Authenticate: Bearer error="invalid_token", error_description="..."` |
| Authorization server unreachable, or its answer is not JSON | 503                                                                            |

| Method                                         | Description                                                                   |
| ---------------------------------------------- | ----------------------------------------------------------------------------- |
| `requires(*scopes)`                            | `requires_scopes(*scopes, scheme=scheme_name)`.                               |
| `async authenticate(conn, *, websocket=False)` | Set `conn.identity` from the token, or raise. Used by `http` and `websocket`. |

OpenAPI: `openapi_scheme` if given; otherwise `openIdConnect` with `metadata_url` when `issuer` is set, else `http` `bearer` (with `bearerFormat: JWT` unless introspecting).

### Sessions

`Sessions(secret, *, cookie="session", max_age=1209600, path="/", domain=None, secure=False, samesite="lax", store=None)`

Middleware that loads a session into `request.session` and `ws.session` from a signed cookie, or, with a `store`, from the store under the session id in a signed cookie.

| Parameter                              | Description                                                                                                                                                  |
| -------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `secret`                               | `str` or `bytes` used to derive the HMAC-SHA256 signing key.                                                                                                 |
| `cookie`                               | Cookie name.                                                                                                                                                 |
| `max_age`                              | Seconds a session stays valid after it was last written, and the cookie's `Max-Age`. `None` makes a browser-session cookie that never expires on the server. |
| `path`, `domain`, `secure`, `samesite` | Cookie attributes. The cookie is always `HttpOnly`.                                                                                                          |
| `store`                                | A [`SessionStore`](#session-stores) holding the session data. Without one, the data is in the cookie.                                                        |

The session is a `dict` whose contents must be JSON-serializable. A missing, malformed, tampered, or expired cookie gives an empty session. After an HTTP request, the cookie is set if the session changed and is not empty, deleted if it changed to empty, and left alone otherwise. Websocket middleware loads the session but never writes it.

| Method           | Description                             |
| ---------------- | --------------------------------------- |
| `dumps(session)` | The signed cookie value for a session.  |
| `loads(value)`   | The session in a cookie value, or `{}`. |

`dumps` and `loads` read and write the cookie without a store.

With a `store`, the cookie holds `<session id>.<signature>`, where the id is 32 random bytes in URL-safe base64. A cookie without a valid signature, or with an id the store has no session for, gives an empty session, and writing that session creates a new id. When the session changes, it is saved under its id with `max_age`; when it changes to empty, it is deleted from the store and the cookie is deleted. Deleting a session from the store ends it for the client that holds its id.

`Connection.session` raises `RuntimeError` when no `Sessions` middleware ran for the connection.

### Session stores

`SessionStore` is a protocol with three async methods:

| Method                                  | Description                                                                                 |
| --------------------------------------- | ------------------------------------------------------------------------------------------- |
| `async load(session_id)`                | The stored session `dict`, or `None` when there is none or it expired.                      |
| `async save(session_id, data, max_age)` | Store `data` under `session_id`, expiring `max_age` seconds from now, or never when `None`. |
| `async delete(session_id)`              | Remove the session, if any.                                                                 |

`MemorySessionStore(max_sessions=100_000)` keeps sessions in the process's memory, as JSON, so `load` returns a copy. Each server process has its own store, and its sessions end when the process exits. Expired sessions are removed when loaded, and every expired session is removed when a new one is saved into a store holding `max_sessions` or more.

### OAuthLogin

`OAuthLogin(*, client_id, client_secret=None, issuer=None, metadata_url=None, authorization_url=None, token_url=None, userinfo_url=None, jwks_url=None, scopes=("openid", "profile", "email"), redirect_uri=None, prefix="/auth", login_path="/login", callback_path="/callback", logout_path="/logout", on_login=None, after_logout="/", token_auth="client_secret_basic", algorithms=("RS256",), timeout=5)`

Browser login with the OAuth 2.0 authorization code flow and PKCE (S256). Requires the `oauth` extra. Pass `issuer`, or both `authorization_url` and `token_url`, otherwise `TypeError`.

| Parameter                                                    | Description                                                                                                                       |
| ------------------------------------------------------------ | --------------------------------------------------------------------------------------------------------------------------------- |
| `client_id`, `client_secret`                                 | Client credentials. Without a secret, the client is public and sends only `client_id`.                                            |
| `issuer`                                                     | Provider issuer. Endpoints are read from its discovery document, and ID tokens are checked against it.                            |
| `metadata_url`                                               | Discovery document URL. Defaults to `<issuer>/.well-known/openid-configuration`.                                                  |
| `authorization_url`, `token_url`, `userinfo_url`, `jwks_url` | Endpoints, overriding the discovery document.                                                                                     |
| `scopes`                                                     | Scopes requested at login.                                                                                                        |
| `redirect_uri`                                               | Callback URL sent to the provider. Defaults to the request's scheme, host, and `root_path` followed by `<prefix><callback_path>`. |
| `prefix`                                                     | Path prefix of the login routes. May be empty.                                                                                    |
| `login_path`, `callback_path`, `logout_path`                 | Paths of the three routes under `prefix`. Each must start with `/`, otherwise `ValueError`.                                       |
| `on_login`                                                   | `on_login(request, claims, tokens)`, sync or async, called at the callback once the provider has vouched for the user. See below. |
| `after_logout`                                               | Where the logout route redirects. A path starting with a single `/` is prefixed with the request's `root_path`.                   |
| `token_auth`                                                 | How the client authenticates to the token endpoint: `client_secret_basic` (HTTP Basic) or `client_secret_post` (form fields).     |
| `algorithms`                                                 | Accepted ID token signing algorithms.                                                                                             |
| `timeout`                                                    | Seconds before a request to the provider fails.                                                                                   |

| Member                        | Description                                                                                                                                                                                                                                                           |
| ----------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `router`                      | A `Router` with the routes below. Include it without a prefix in a router that has `Sessions` middleware.                                                                                                                                                             |
| `required()`                  | Middleware setting `identity` from the session. Without a signed-in user: a `GET` or `HEAD` request whose `Accept` header contains `text/html` gets a 303 redirect to `<root_path><prefix><login_path>?next=<path and query>`; other requests and websockets get 401. |
| `async access_token(request)` | The user's access token, or `None` without one. When the token expires within 30 seconds and a refresh token is stored, it is refreshed first and the session updated.                                                                                                |
| `login_path`                  | `<prefix><login_path>`.                                                                                                                                                                                                                                               |

| Route                            | Behavior                                                                                                                                                                                                                                   |
| -------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `GET <prefix><login_path>?next=` | Stores a new state, nonce, PKCE verifier, and `next` in the session, then 303-redirects to the authorization endpoint. `next` must be a path on this site, including any `root_path`; anything else, or no `next`, becomes `<root_path>/`. |
| `GET <prefix><callback_path>`    | Consumes the stored login attempt, exchanges the code for tokens, and signs the user in, then 303-redirects to `next`.                                                                                                                     |
| `GET <prefix><logout_path>`      | Clears the session and 303-redirects to `after_logout`.                                                                                                                                                                                    |

The callback reads claims from the ID token when `issuer` is set and the token response has an `id_token`: the token is checked as by `OAuthBearer` with the issuer and `client_id` as audience, and its `nonce` must match. Otherwise claims come from the userinfo endpoint, called with the access token.

| Callback condition                                            | Response                                  |
| ------------------------------------------------------------- | ----------------------------------------- |
| `error` parameter from the provider                           | 401 `login failed: <description>`         |
| No stored login attempt, no `code`, or `state` does not match | 400                                       |
| Token endpoint answers 4xx, or without `access_token`         | 401 `token request failed: <description>` |
| ID token invalid or nonce mismatch, or userinfo request fails | 401                                       |
| Provider unreachable or answers 5xx                           | 503                                       |
| `on_login` returns a false value                              | 403 `login refused`                       |

The stored login attempt is removed on every callback, so a callback URL works at most once.

`on_login` receives the request, the claims (from the ID token or the userinfo endpoint), and the token endpoint's response. A sync `on_login` runs where a sync handler would (see [Handlers](#handlers)). It returns:

- `True` (or another true value that is not an `Identity`) to sign the user in with the provider's subject, granted scopes, and claims;
- an `Identity` to sign the user in with its `subject`, its `scopes`, and its `claims`, or the provider's claims when it has none. The session must be able to store them as JSON;
- a false value to refuse the login with 403.

An `HTTPException` it raises becomes the response.

Session keys used: `login` during a login; afterwards `user` (`sub`, `scopes`, `claims`) and `tokens` (`access_token`, `refresh_token`, `expires_at`). The identity set by `required()` has `scheme="session"`, `subject` from the `sub` claim or else `id`, `scopes` from the token response's `scope` or else the requested scopes, and the claims.

### requires_scopes

`requires_scopes(*scopes, scheme=None)`

Returns middleware that checks `identity.scopes` contains every scope in `scopes`. Without an identity the response is 401. With missing scopes it is 403; when the identity's scheme is `bearer`, the response carries `WWW-Authenticate: Bearer error="insufficient_scope", scope="..."`. Place it after the authentication middleware. When `scheme` is given, the API docs list the scopes as the requirement for that security scheme.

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

## Handlers

A handler is a sync or async function. On Flask and `falcon.App`, which are WSGI, a sync handler runs on the server's request thread. On every other framework it runs in a worker thread (`asyncio.to_thread`), so it does not block the event loop.

On Flask and `falcon.App`, each request runs on an idle event loop from a pool shared by the server's threads, in a fresh copy of the request thread's context. Tasks a request leaves running are cancelled once its response is complete, and the loop goes back to the pool.

Each parameter is filled from the first source that applies:

| Parameter                                                                      | Value                                                                    |
| ------------------------------------------------------------------------------ | ------------------------------------------------------------------------ |
| annotated `Request`, or named `request`                                        | the request                                                              |
| annotated `Annotated[T, marker]` with a [parameter marker](#parameter-markers) | the value from the marker's location, validated as `T`                   |
| name matches a path parameter                                                  | the converted path value                                                 |
| annotated `Identity`                                                           | `request.identity`; 401 if it is `None` and the parameter has no default |
| annotated `BackgroundTasks`                                                    | a new [`BackgroundTasks`](#background-tasks) for this request            |
| annotated `bytes`                                                              | `await request.body()`                                                   |
| annotated `FormData`                                                           | `await request.form()`, with the limits of the handler's `Form` marker   |
| annotated `UploadFile`                                                         | the file in the form field of the same name                              |
| annotated with a [model type](#route-options)                                  | the JSON body, validated as that type                                    |
| any other                                                                      | the query parameter of the same name, validated as its annotation        |

`X | None` is treated as `X` when choosing the source. A parameter without a value uses its default.

Other `Annotated` metadata, such as pydantic's `Field(...)`, `StringConstraints`, `AfterValidator`, `BeforeValidator`, and `WrapValidator`, is kept when the value is validated, with or without a parameter marker in the same `Annotated`. Validation uses `Annotated[T, *metadata]`, and the OpenAPI schema includes what the metadata adds, such as a `description` or `exclusiveMinimum`.

Validation uses msgspec for types involving a `Struct` and pydantic for everything else. A JSON body is validated from its raw bytes, so pydantic applies its JSON-mode rules, as `model_validate_json` does: a strict model accepts an ISO 8601 string for a `datetime` field, for example. Without pydantic, `str`, `int`, `float`, `bool`, enums, `dict`, `list`, and unannotated parameters still work; `bool` accepts `1/0`, `true/false`, `yes/no`, `on/off`. A path value already converted to the annotated type is not validated again, unless the annotation has other metadata.

When parameters are missing or invalid, every error is collected and the response is `RequestValidationError`: status 422 with body `{"detail": [error, ...]}`. Each error has `type`, `loc`, `msg`, and `input`. `loc` starts with `"query"`, `"header"`, `"cookie"`, `"path"`, or `"file"` followed by the wire name, or with `"body"` followed by the path to the failing field.

Websocket handlers must be async. Their parameters are filled the same way, except that the connection is a parameter annotated `WebSocket` or named `websocket` or `ws`, and body sources do not apply. Validation errors close the connection with 1008 and a reason listing the errors, cut to the 123 bytes a close frame allows.

### Parameter markers

Used as `Annotated[T, Marker(...)]`. Every marker takes `alias`, `description`, `examples`, and `deprecated`; the last three only affect the OpenAPI document.

| Marker                                | Source                                                                               | Name on the wire                                                                     |
| ------------------------------------- | ------------------------------------------------------------------------------------ | ------------------------------------------------------------------------------------ |
| `Query()`                             | query string. `list[T]` (and `tuple`, `set`) collects every value of a repeated key. | `alias`, else the parameter name                                                     |
| `Header(convert_underscores=True)`    | request headers. `list[T]` collects every value.                                     | `alias`, else the parameter name with `_` replaced by `-` when `convert_underscores` |
| `Cookie()`                            | request cookies                                                                      | `alias`, else the parameter name                                                     |
| `Path()`                              | path parameters                                                                      | `alias`, else the parameter name                                                     |
| `Body(media_type="application/json")` | the JSON body, for types that are not model types, such as `int`                     | not used                                                                             |
| `Form(**limits)`                      | the form, for a `FormData` parameter                                                 | not used                                                                             |
| `File(**limits)`                      | the file in a form field, for an `UploadFile` parameter                              | `alias`, else the parameter name                                                     |

`Form` and `File` take the limits of `request.form()` as keyword arguments with the same defaults: `max_files=1000`, `max_fields=1000`, `max_part_size=1048576`. A handler's form is parsed once, so every `FormData` and `UploadFile` parameter of the handler uses the limits of its `Form` and `File` markers, and those markers must all give the same limits. `compile` and `apply` raise `TypeError` when they differ, and when a `Form` marker is on a parameter that is not `FormData` or a `File` marker on one that is not `UploadFile`.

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

When the route has a response model (see `response_model` in [route options](#route-options)), any returned value other than a `Response` is validated against it and serialized as JSON from the validated value, which drops fields not in the model. Pydantic types are serialized with `by_alias=True`, as FastAPI does, so a field with an alias is written under its alias. Pydantic models, dataclasses, and msgspec `Struct`s returned without a response model are serialized as JSON too. A return value that fails response validation raises `baseroute.models.ValidationFailure`, which the framework reports as an unhandled error.

## Request

`Request(method, url, *, path_params=None, headers=(), client=None, body=b"", stream=None, form=None, root_path="", native=None)`

Backends construct requests; handlers receive them.

| Member          | Type                      | Description                                                                                                                     |
| --------------- | ------------------------- | ------------------------------------------------------------------------------------------------------------------------------- |
| `method`        | `str`                     | Upper-case method.                                                                                                              |
| `url`           | `URL`                     | Full URL as received, including `root_path` (see [Framework support](#framework-support)).                                      |
| `path`          | `str`                     | `url.path`.                                                                                                                     |
| `root_path`     | `str`                     | The path the app is served under, without a trailing `/`; `""` when there is none. See [Framework support](#framework-support). |
| `query`         | `QueryParams`             | Parsed from `url.query` on first access.                                                                                        |
| `path_params`   | `dict[str, Any]`          | Converted path parameters.                                                                                                      |
| `headers`       | `Headers`                 | Request headers.                                                                                                                |
| `cookies`       | `dict[str, str]`          | Parsed from every `Cookie` header on first access.                                                                              |
| `client`        | `Address \| None`         | Peer address, when the framework reports it.                                                                                    |
| `state`         | `dict[str, Any]`          | Per-request storage for middleware and handlers.                                                                                |
| `identity`      | `Identity \| None`        | Set by authentication middleware; `None` by default.                                                                            |
| `session`       | `dict[str, Any]`          | Session data from `Sessions` middleware. Raises `RuntimeError` without it.                                                      |
| `native`        | `Any`                     | The framework's own request object.                                                                                             |
| `max_body_size` | `int \| None`             | The body size limit set by [`MaxBodySize`](#maxbodysize); `None` for no limit.                                                  |
| `stream()`      | async iterator of `bytes` | Body chunks. Raises `RuntimeError` if the body was already streamed.                                                            |
| `body()`        | coroutine → `bytes`       | The whole body, cached after the first read.                                                                                    |
| `text()`        | coroutine → `str`         | The body decoded as UTF-8.                                                                                                      |
| `json()`        | coroutine → `Any`         | The body decoded as JSON; an empty body gives `None`.                                                                           |
| `form()`        | coroutine → `FormData`    | The parsed form, cached. Raises `UnsupportedMediaType` for other content types and `BadRequest` (see below).                    |

`form()` parses a multipart body as it streams in and writes each file to its `UploadFile` as it arrives. Text before the first boundary and after the last one is ignored, and a body that ends before its closing boundary keeps the parts completed before the end. Besides syntax errors, `form()` raises `BadRequest` when the boundary is longer than 256 bytes, a part has more than 8 headers or a header line longer than 4224 bytes, or a field name, filename, or field value is not UTF-8.

`form(*, max_files=1000, max_fields=1000, max_part_size=1048576)` stops reading the body and raises `BadRequest` (400) as soon as the form crosses one of its limits. The detail is plain text, worded as Starlette words it:

| Limit           | Applies to                                                                                                  | Detail                                                                                                                                           |
| --------------- | ----------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------ |
| `max_files`     | multipart parts with a filename                                                                             | `Too many files. Maximum number of files is {max_files}.`                                                                                        |
| `max_fields`    | multipart parts without a filename; non-empty `&`-separated fields of an urlencoded body                    | `Too many fields. Maximum number of fields is {max_fields}.`                                                                                     |
| `max_part_size` | the value of a multipart part without a filename; the encoded `name=value` of an urlencoded field, in bytes | `Part exceeded maximum size of {max_part_size // 1024}KB.` (multipart), `Field exceeded maximum size of {max_part_size // 1024}KB.` (urlencoded) |

A form with exactly the maximum number of files or fields, or a field of exactly `max_part_size` bytes, is accepted. File contents have no size limit: they are written to each `UploadFile`, which keeps up to 1 MiB in memory and the rest in a temporary file. A form already parsed is returned whatever limits a later call passes.

## Responses

| Class                                                                          | Description                                                                                                                                                  |
| ------------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `Response(content=b"", status=200, headers=None, media_type=None)`             | `str` content is UTF-8 encoded. No content type is set unless `media_type` is given.                                                                         |
| `PlainTextResponse(content, status=200, headers=None)`                         | `text/plain; charset=utf-8`.                                                                                                                                 |
| `HTMLResponse(content, status=200, headers=None)`                              | `text/html; charset=utf-8`.                                                                                                                                  |
| `JSONResponse(content, status=200, headers=None)`                              | Compact JSON, UTF-8, `application/json`. See [JSON encoding](#json-encoding).                                                                                |
| `RedirectResponse(url, status=307, headers=None)`                              | Sets `location` (percent-encoded).                                                                                                                           |
| `StreamingResponse(content, status=200, headers=None, media_type=None)`        | `content` is a sync or async iterable of `str` or `bytes`.                                                                                                   |
| `FileResponse(path, status=200, headers=None, media_type=None, filename=None)` | Sends the whole file and sets `content-length`. `filename` sets an attachment `content-disposition`. The media type is guessed from the name when not given. |
| `EventSourceResponse(content, status=200, headers=None)`                       | `text/event-stream` with `cache-control: no-cache` and `x-accel-buffering: no`. Items are `ServerSentEvent`s or values used as event data.                   |

Every response has `status: int`, `headers: Headers`, `body: bytes` (empty for streaming responses), and `background`, a no-argument async callable such as a `BackgroundTasks` to run after the response is sent, or `None` (the default). Streaming responses also have `body_iterator()`, an async generator of `bytes`.

A sync `content` iterable other than a list or tuple is advanced with one `next()` call per item in a worker thread (`asyncio.to_thread`), so a blocking iterator does not block the event loop. If the response stops before the iterable is exhausted, for example because the client disconnected, the iterator's `close()` is called in a worker thread after any `next()` in progress returns. On Flask and `falcon.App` the iterable is advanced on the server's request thread.

### Background tasks

`BackgroundTasks()`

| Member                               | Description                                                                                                      |
| ------------------------------------ | ---------------------------------------------------------------------------------------------------------------- |
| `add_task(func, /, *args, **kwargs)` | Queue `func(*args, **kwargs)`. `func` is sync or async.                                                          |
| `tasks`                              | The queued `(func, args, kwargs)` tuples, in order.                                                              |
| `await tasks()`                      | Call each queued function in order. A sync function runs where a sync handler would (see [Handlers](#handlers)). |

An exception from a task is logged to the `baseroute` logger with its traceback, and the next task still runs.

A handler parameter annotated `BackgroundTasks` receives a new instance. When the handler returns, its tasks become the response's `background`; if the handler returned a response whose `background` is already set to something else, that callable is added as the last task. A handler that raises `HTTPException` has its tasks dropped. A handler with this parameter does not take the faster path for plain `dict` and `list` results.

When `background` runs, by framework:

| Framework                    | `background` runs                                                                                                     |
| ---------------------------- | --------------------------------------------------------------------------------------------------------------------- |
| FastAPI, Starlette, Litestar | after the response is sent, in the same request, as Starlette's background tasks do                                   |
| Falcon ASGI                  | after the response is sent, with `resp.schedule`                                                                      |
| Tornado, aiohttp             | after the response is sent, in the handler; on aiohttp the response is written by baseroute instead of returned       |
| Flask, Falcon WSGI           | when the server closes the response body, which it does once the body is sent; this holds the server's request thread |
| Quart                        | alongside sending the response, as a Quart background task (`app.add_background_task`)                                |
| Robyn                        | alongside sending the response, as a task on Robyn's event loop                                                       |

On `falcon.App` (WSGI), `apply` gives the app a subclass whose `__call__` wraps the body Falcon returns, because Falcon drops the body of HEAD, 204, and 304 responses without closing it. A body wrapped this way is not sent with `wsgi.file_wrapper`.

### JSON encoding

`JSONResponse` encodes with [xorjson](https://pypi.org/project/xorjson/), a dependency wherever it has wheels: Linux with glibc, macOS on Apple silicon, and Windows. Python's `json` module encodes, with the same compact separators and without escaping non-ASCII characters, the values xorjson rejects (integers beyond 64 bits, dict keys that are not strings, and instances of `float` subclasses) and everything on platforms without xorjson. The two write these values differently:

| Value                                                | xorjson             | Python's `json`                |
| ---------------------------------------------------- | ------------------- | ------------------------------ |
| `float("nan")`, `float("inf")`, `float("-inf")`      | `null`              | `NaN`, `Infinity`, `-Infinity` |
| Floats between -0.0001 and 0.0001, such as `0.00001` | `0.00001`, `1.5e-7` | `1e-05`, `1.5e-07`             |

Both write the same value for every float. xorjson also encodes `uuid.UUID` values as strings and `enum.Enum` members as their values, which Python's `json` rejects. Datetimes, dataclasses, and other types that Python's `json` cannot encode raise `TypeError` with either encoder.

`FileResponse` is sent with the framework's own file sending where there is one:

| Framework                    | How the file is sent                                                                                              |
| ---------------------------- | ----------------------------------------------------------------------------------------------------------------- |
| aiohttp                      | `loop.sendfile`; in chunks on event loops without it, such as uvloop                                              |
| Flask, `falcon.App`          | the server's `wsgi.file_wrapper` (gunicorn's uses `sendfile`); in chunks on servers without one, such as werkzeug |
| FastAPI, Starlette, Litestar | the `http.response.pathsend` ASGI extension when the server offers it (uvicorn does not); otherwise as Quart      |
| Quart, Falcon ASGI, Robyn    | a file no larger than one chunk as a plain response, read in one step; a larger file in chunks                    |
| Tornado                      | in chunks                                                                                                         |

Chunks are `FileResponse.chunk_size` bytes (1 MiB), each read in a worker thread on async frameworks and on the request's thread on WSGI. The file is opened by the first read and closed by the read that reaches its end, or as soon as the response stops early. On every framework the response has the status and headers baseroute set and the whole file: `Range`, `If-Modified-Since`, and `If-None-Match` are not answered, and no `etag`, `last-modified`, or `accept-ranges` header is added. A HEAD request gets the headers without the body. Robyn sends a file larger than one chunk without `content-length`, as it does every streaming response. A middleware that replaces a `FileResponse`, for example with a `StreamingResponse` over its `body_iterator()`, gets the chunked path.

`Response.set_cookie(key, value="", *, max_age=None, expires=None, path="/", domain=None, secure=False, httponly=False, samesite="lax")` adds a `set-cookie` header. `expires` is a timezone-aware `datetime` or seconds from now. `samesite` is `"lax"`, `"strict"`, `"none"`, or `None` to omit it.

`Response.delete_cookie(key, *, path="/", domain=None)` adds a `set-cookie` header that expires the cookie.

### ServerSentEvent

`ServerSentEvent(data=None, event=None, id=None, retry=None, comment=None)`, a dataclass. `encode()` returns the event in wire format. Non-string `data` is encoded as JSON, and multi-line data is split into several `data:` lines.

## WebSocket

| Member                                                                                                            | Description                                                   |
| ----------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------- |
| `url`, `path`, `root_path`, `query`, `path_params`, `headers`, `cookies`, `client`, `state`, `identity`, `native` | As on `Request`.                                              |
| `accept()`                                                                                                        | Accept the connection. Does nothing once accepted.            |
| `receive()`                                                                                                       | Next message as `str` (text frame) or `bytes` (binary frame). |
| `receive_text()`, `receive_bytes()`, `receive_json()`                                                             | Next message converted.                                       |
| `send(data)`                                                                                                      | Send `str` as a text frame or `bytes` as a binary frame.      |
| `send_text(data)`, `send_bytes(data)`, `send_json(data)`                                                          | Send a typed frame. `send_json` sends text.                   |
| `close(code=1000, reason="")`                                                                                     | Close the connection. Further calls do nothing.               |
| `accepted`                                                                                                        | `True` after `accept`.                                        |
| `closed`                                                                                                          | `True` after `close`, or once the client is gone.             |
| `async for message in ws`                                                                                         | Iterate over incoming messages until the client disconnects.  |

The connection is accepted before the handler is called and closed with 1000 after it returns. On a route registered with `accept=False`, middleware and the handler run before the connection is accepted, and the handler accepts it with `accept()` or through `native` (for example a Starlette `WebSocket`'s `accept()`); raising `WebSocketException` before then refuses the handshake. baseroute does not close a connection again that the handler already closed through `native`, or whose client disconnect it already received there. Receives and sends after the client has disconnected, and sends once `closed` is `True`, raise `WebSocketDisconnect`, never the framework's or server's own exception. If the handler raises `WebSocketException`, the connection is closed with its code and reason. A missing required query parameter closes the connection with 1008 before it is accepted.

`Request` and `WebSocket` both subclass `Connection`, which holds the members they share: `url`, `path`, `root_path`, `query`, `path_params`, `headers`, `cookies`, `client`, `state`, `identity`, and `native`.

## Identity

`Identity(subject=None, scopes=frozenset(), claims={}, scheme="")`, a frozen dataclass describing who made a request. `subject` identifies the caller, `scopes` holds granted permissions, `claims` holds any extra attributes (for example, token claims), and `scheme` names the authentication method that set it.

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

`RequestValidationError(errors)`: a 422 `UnprocessableContent` raised when handler parameters fail validation. `errors` is the list of errors, and the response body is `{"detail": errors}`. See [Handlers](#handlers).

`WebSocketException(code=1008, reason="")`: raised from a websocket handler, closes the connection with `code` and `reason`.

`WebSocketDisconnect(code=1000, reason="")`: raised by websocket receives and sends after the client disconnects.

Exceptions of other types propagate to the framework, which handles them as unhandled errors.

### Exception handlers

A key registered with `exception_handler` or `add_exception_handler` is an exception class or a status code. For an exception raised by a handler, by middleware, or by a failed path conversion (`NotFound`), the handler used is:

1. for an `HTTPException`, the one registered for its `status`;
1. otherwise the one registered for the nearest class in the exception's method resolution order, so a handler for a class also answers its subclasses.

The handler is called with the request and the exception. It is sync or async (a sync one runs where a sync route handler would; see [Handlers](#handlers)), and its return value is converted like a route handler's. An `HTTPException` it raises becomes the response. An `HTTPException` with no matching handler becomes its usual response, and any other exception with no matching handler propagates to the framework as it would without handlers.

A router's handlers apply to its own routes and those of routers included in it, and a handler registered on an included router takes precedence over one for the same key on a router that includes it. An exception from a route handler is answered before the route's middleware sees the response, as in Starlette, and middleware can still change that response. Exception handlers cover HTTP routes only: websocket routes, mounted apps, and requests that match no route are not affected.

## Status enums

| Name             | Description                                                                                                                                                                                                                                                                                                                                                                |
| ---------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `HTTPStatus`     | Re-export of `http.HTTPStatus`.                                                                                                                                                                                                                                                                                                                                            |
| `Method`         | `StrEnum` of `GET`, `HEAD`, `POST`, `PUT`, `PATCH`, `DELETE`, `OPTIONS`, `TRACE`, `CONNECT`.                                                                                                                                                                                                                                                                               |
| `WebSocketClose` | `IntEnum` of close codes: `NORMAL` (1000), `GOING_AWAY` (1001), `PROTOCOL_ERROR` (1002), `UNSUPPORTED_DATA` (1003), `NO_STATUS` (1005), `ABNORMAL` (1006), `INVALID_PAYLOAD` (1007), `POLICY_VIOLATION` (1008), `MESSAGE_TOO_BIG` (1009), `MANDATORY_EXTENSION` (1010), `INTERNAL_ERROR` (1011), `SERVICE_RESTART` (1012), `TRY_AGAIN_LATER` (1013), `BAD_GATEWAY` (1014). |

## OpenAPI

`OpenAPI(title="API", version="0.1.0", *, description=None, servers=(), tags=(), openapi_url="/openapi.json", docs_url="/docs", redoc_url="/redoc")`

Describes a router as an OpenAPI 3.1 document.

| Member                     | Description                                                                                                                                                            |
| -------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `schema(router_or_routes)` | The document as a `dict`. Accepts a `Router` or the routes from `router.compile()[0]`.                                                                                 |
| `router(routes)`           | A `Router` serving the document at `openapi_url`, Swagger UI at `docs_url`, and ReDoc at `redoc_url`. A URL set to `None` is not served; the pages need `openapi_url`. |

The served pages load the document from the request's `root_path` followed by `openapi_url`. When the request has a `root_path` and no entry in `servers` has it as its `url`, the served document lists `{"url": <root_path>}` first in `servers`, as FastAPI does. `schema()` returns the document without it.

When passed to `apply(app, openapi=...)`, the served routes are added to the app. FastAPI, Robyn, and Litestar apps instead get the routes added to their own OpenAPI document, served at their own URLs, and the `OpenAPI` argument is not used. A Robyn or Litestar app created with OpenAPI disabled is treated like the other frameworks. On Litestar the routes are added to the served document (`/schema/openapi.json` and the docs pages) but not to `app.openapi_schema`, so `litestar schema openapi` leaves them out.

The document contains:

- `info`, `servers`, and `tags` from the constructor.
- One operation per route and method, except routes with `include_in_schema=False` and the `OPTIONS` routes added for preflight middleware. Paths use `{name}` without converters; `path` parameters appear as plain strings.
- Parameters from path, query, header, and cookie sources, with schemas from their types and the details given to their markers. Parameters with defaults are optional, and defaults that serialize as JSON are included.
- A request body for the JSON body (`application/json`), forms and uploads (`multipart/form-data`), or `bytes` (`application/octet-stream`).
- A success response with the route's `status` (default 200) and, when the handler's return type or response model is known, its content: JSON for a response model, model types, and plain values, `text/plain` for a `str` return type, and `application/octet-stream` for a `bytes` return type. A 422 response is added when the route validates a query, header, cookie, or body value.
- Named model types (pydantic models, dataclasses, `TypedDict`s, `Struct`s, and enums) under `components.schemas`, referenced with `$ref`. Pydantic names them as FastAPI does: by class name, with the module path added when two types share a name (`shop__models__Item`), and with type arguments for generic models (`Page_Item_`).
- Request bodies and parameters described in pydantic's validation mode, and responses (including `responses` entries) in serialization mode, which lists computed fields and uses serialization aliases. A model whose two schemas differ appears twice, as `Name-Input` and `Name-Output`.
- `openapi_extra` of each route, merged into its operation.
- Security requirements and schemes from each middleware's `openapi_security`.

Mounted ASGI apps are not in the document.

## Framework support

`apply` chooses a backend from the app's class or its base classes.

| App class                                             | HTTP | Websockets                                       | Request body        | Client port | Mounted ASGI apps |
| ----------------------------------------------------- | ---- | ------------------------------------------------ | ------------------- | ----------- | ----------------- |
| `fastapi.FastAPI`, `starlette.applications.Starlette` | yes  | yes                                              | streamed            | yes         | yes               |
| `flask.Flask`                                         | yes  | with `flask-sock`                                | streamed            | yes         | no                |
| `quart.Quart`                                         | yes  | yes                                              | streamed            | yes         | yes               |
| `tornado.web.Application`                             | yes  | yes                                              | streamed            | no          | no                |
| `robyn.Robyn`                                         | yes  | without path parameters, close codes, or headers | buffered, see below | no          | no                |
| `falcon.App`                                          | yes  | no                                               | streamed            | yes         | no                |
| `falcon.asgi.App`                                     | yes  | yes                                              | streamed            | yes         | yes               |
| `aiohttp.web.Application`                             | yes  | yes                                              | streamed            | yes         | no                |
| `litestar.Litestar`                                   | yes  | yes                                              | streamed            | yes         | yes               |

Tornado passes the body on as it arrives, up to its `max_body_size` (100 MB by default). Robyn's Rust server reads the whole body before it calls Python, and Robyn's `Request` (as of 0.88) exposes only the complete `body`, so `request.stream()` yields it as one chunk.

Robyn parses multipart bodies itself: `FormData` keys uploaded files by filename instead of field name, with content type `application/octet-stream`. `form()` checks its limits against the form Robyn parsed, so a form over a limit gets the same 400 response as on other frameworks, but only after Robyn has read and parsed the whole body. Robyn keeps one value per field name, so repeated field names count once. Urlencoded bodies are parsed by baseroute on every framework.

Robyn passes path parameters and query strings on without percent-decoding them ([Robyn issue #1438](https://github.com/sparckles/Robyn/issues/1438)). baseroute decodes both, so handlers get the same values as on other frameworks.

`root_path` comes from:

| App class                                                                                                                     | `root_path`                                      |
| ----------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------ |
| `fastapi.FastAPI`, `starlette.applications.Starlette`, `quart.Quart`, `falcon.asgi.App`, `litestar.Litestar`, `router.asgi()` | the ASGI scope's `root_path`                     |
| `flask.Flask`, `falcon.App`, `router.wsgi()`                                                                                  | WSGI `SCRIPT_NAME`                               |
| `tornado.web.Application`, `aiohttp.web.Application`, `robyn.Robyn`                                                           | always `""`; these frameworks have no equivalent |

On FastAPI and Starlette, `url` is built from the ASGI `path` alone, so it includes the root path only when the server puts it there: uvicorn adds the root path to the path it receives, and hypercorn passes the path on as received. Quart and Litestar add the root path to a `path` that does not start with it, and `falcon.asgi.App` always adds it.

Routes are matched by the framework against the path after the root path. uvicorn includes the root path in the ASGI `path`, and every ASGI framework above removes it before matching except `falcon.asgi.App` (as of Falcon 4.4), which matches the whole `path`: under `uvicorn --root-path` its routes, its own and baseroute's, answer 404 unless the root path is removed from `path` before the request reaches Falcon.

### Plain ASGI and WSGI apps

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

#### Robyn's JSON encoding

With `apply(app, native_json=True)` on a Robyn app, a route without middleware hands its result to Robyn when the result is a `dict` or `list`, or a value its response model dumps to one, and the route sets no `status` and the handler returns no status or headers. Robyn encodes it with orjson and sends it with `content-type: application/json`. Other results and routes with middleware use baseroute's encoding. Other frameworks ignore the option.

Robyn's encoding (as of 0.88) writes NaN, infinity, and small floats as xorjson does (see [JSON encoding](#json-encoding)), but differs from baseroute's for these values:

| Value                                        | baseroute                            | Robyn with `native_json=True` |
| -------------------------------------------- | ------------------------------------ | ----------------------------- |
| Integers below -2\*\*63 or above 2\*\*64 - 1 | encoded                              | 500 Internal Server Error     |
| Dict keys that are not strings               | converted to strings, as `json` does | 500 Internal Server Error     |
| Instances of `float` subclasses              | encoded as the float                 | 500 Internal Server Error     |

[Robyn issue #1458](https://github.com/sparckles/Robyn/issues/1458) reports publicly disclosed vulnerabilities in orjson without a fixed release (December 2026). Robyn installs it either way and uses it for its own handlers and `request.json()`; with `native_json=True`, baseroute's results also pass through it.

Quart cancels a websocket handler when the client disconnects, so `receive` does not raise `WebSocketDisconnect` and code after `async for message in ws` does not run. Cleanup in a `finally` block still runs.

Tornado and Robyn accept a websocket before baseroute runs any middleware or handler, so on a route with `accept=False` the handshake has already completed and `accept()` does nothing; a refusal closes the open connection. aiohttp accepts a refused connection before closing it, so the client receives the close code and reason. On the ASGI frameworks a connection refused before `accept()` fails the handshake, and servers such as uvicorn answer it with 403.

Robyn (as of 0.88) does not report a failed send: sends to a client that has left do nothing, and Robyn cancels the handler five seconds after the client disconnects.

Falcon ASGI checks for client disconnects only while sending its own `resp.sse` events, so on `falcon.asgi.App` a streaming response keeps pulling from its iterable after the client leaves, until the iterable ends.

aiohttp freezes an app's router when the app starts, so `apply` must be called before `web.run_app(app)` or `AppRunner.setup()`; applying to a started app raises `RuntimeError`. aiohttp adds `content-type: application/octet-stream` to responses that have a body but no content type.

Each route path becomes one native route that dispatches by method. HEAD requests use the GET handler when no HEAD handler is registered. The framework rejects methods not registered on a path, usually with 405. Litestar answers `OPTIONS` itself, with 204 and an `Allow` header, on paths without an `OPTIONS` route.
