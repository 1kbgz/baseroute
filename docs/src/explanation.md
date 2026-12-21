# About baseroute

This page discusses why baseroute is built the way it is: why routers are lazy, why every framework receives untyped routes, how types become validation and API docs, how authentication works on every event loop model, and where the frameworks still differ.

## Routers describe, apps execute

Most Python web frameworks register a route the moment the decorator runs: `@app.get` needs an `app`. That ties every handler to one framework and to one application object, and it makes the order of registration matter.

A baseroute `Router` is a description instead. Decorators append entries to a list, `include` appends a reference to another router, and `middleware` appends to the router's own middleware list. Nothing is resolved until `apply` (or `compile`) walks the tree. Because of this, a middleware registered after `include` still applies to the included routes, the same router can be applied to a FastAPI app for production and a Flask app for an internal tool, and a library can ship a router without knowing which framework its users run.

The cost is that mistakes such as a duplicate route surface at `apply` time rather than at import time. Malformed path templates are still rejected when the decorator runs, since that check needs no other routes.

## What apply does

`apply` first compiles the router into framework-neutral endpoints:

1. Prefixes are joined and each route's middleware stack is collected, outer routers first.
1. Each handler's signature is inspected once to decide where every parameter comes from. Requests never pay for `inspect` again.
1. Routes with the same path are grouped, so a `GET` and a `DELETE` on `/items/{id}` become one endpoint that dispatches by method. Tornado and Falcon register one handler class per path, so grouping is what lets them host several baseroute handlers on one path.

Middleware that sets `preflight`, such as `CORS`, changes step 3. Browsers send a CORS preflight as an `OPTIONS` request, and if no `OPTIONS` route exists the framework rejects it before baseroute runs. So when a path's middleware includes a preflight middleware, compiling adds an `OPTIONS` route for that path, and the middleware answers it. Paths without such middleware are left alone, so `OPTIONS` behaves as the framework defines it.

A backend then turns each endpoint into a native route. The adapter converts the framework's request into a `Request`, awaits the endpoint, and converts the resulting `Response` back. Middleware runs inside the endpoint, so it behaves the same on every framework; it does not interact with the framework's own middleware, which still runs outside baseroute's. Websocket middleware runs before baseroute accepts the connection, which is what lets an authentication check reject the handshake rather than closing an open socket.

## Why path parameters are converted in one place

Frameworks disagree on path syntax (`{id}`, `<id>`, `:id`, `(?P<id>...)`) and on converters: Flask's `float` requires a decimal point while Starlette's does not, Robyn has no converters at all, and Tornado only has regular expressions. If baseroute passed `{id:int}` through to each framework's own converter, the same route would match different URLs depending on where it ran.

Instead, the Rust core parses the template once and renders it with untyped parameters in each framework's syntax. The framework only matches the shape of the path. The raw strings come back to baseroute, and the Rust core converts them, so `int`, `float`, and `uuid` accept exactly the same values everywhere and a mismatch always produces 404. The `path` converter is the exception that must be rendered natively, because only the framework can match across `/`.

One consequence is that `/items/{id:int}` and `/items/{name}` on the same router look identical to the framework. The first registered wins, and a non-numeric id returns 404 instead of falling through to the second route.

## Types, validation, and the API document

FastAPI showed that one set of type annotations can drive parsing, validation, error messages, and documentation. baseroute follows the same approach, but it has to do so without FastAPI's machinery, because the same handler might run on Flask or Tornado.

When a router compiles, each handler's signature is turned into a list of parameters, each with a source (path, query, header, cookie, body, and so on) and a validator for its type. That list is used twice: once per request to bind arguments, and once to describe the route in OpenAPI. Because both come from one list, the document cannot drift from what the handler accepts.

Validation is delegated to pydantic or msgspec instead of being written again. Pydantic covers the widest range of types, including dataclasses and `TypedDict`s, and produces the error format that FastAPI users already know, so baseroute uses it by default and shapes msgspec's errors to match. msgspec is used only for types that involve a `Struct`, because those are the cases where someone chose msgspec. Neither library is a hard dependency: a router that only uses `str`, `int`, `float`, and `bool` parameters works without either.

Path parameters are the one place where a bad value gives 404 instead of 422. A path like `/items/{id:int}` is a statement about which URLs exist: `/items/abc` is not an item with an invalid id but a URL that matches nothing. Query parameters, headers, and bodies are inputs to a URL that does exist, so their errors are 422.

FastAPI, Robyn, and Litestar already publish an OpenAPI document and serve docs pages for it. Serving a second document from baseroute would split the API across two pages, so on those frameworks `apply` merges baseroute's operations and component schemas into the framework's own document. The native routes and the baseroute routes then appear together, and settings such as FastAPI's `docs_url` keep working. Other frameworks have no document to merge into, so baseroute serves its own when asked.

## Authentication across event loops

`OAuthBearer` has to fetch signing keys and call introspection endpoints, and the obvious way to do that is to keep one `httpx2.AsyncClient` for the life of the middleware. That breaks on Flask and Falcon WSGI, where each request runs in its own short-lived event loop: a client created during one request is tied to that request's loop and fails when the next request uses it. So the middleware keeps only plain data between requests (the key set, the discovery document, and introspection answers) and opens a client for each fetch. Fetches are rare, because keys are cached for `cache_seconds`, so the cost of a new connection does not matter.

Caching keys raises the question of key rotation. When a token names a key that is not in the cached set, the server may have rotated keys, so the middleware fetches the set again. Anyone can send a token with a made-up key ID, so that refetch is limited to once every 30 seconds; otherwise each such request would also hit the authorization server.

Browser login uses the same rule for its own state: the login attempt (state, nonce, and PKCE verifier) lives in the session cookie instead of in server memory. A process-wide store would not be shared between workers or survive a restart, and it would need cleaning up after abandoned logins. The cookie is signed, not encrypted, which is enough because none of the three values is secret from the browser that holds them: they only have to match what comes back from the provider. The attempt is removed on the first callback, whatever its outcome, so a leaked callback URL cannot be replayed.

An unreachable authorization server gives 503 rather than 401. The token may well be valid, and telling a client its credentials are wrong would send it to log in again when retrying later is the right response.

## Sync and async

The core of baseroute is async: endpoints, middleware, and body access are coroutines. Each kind of framework runs that core differently.

ASGI frameworks (FastAPI, Starlette, Quart, Falcon ASGI, Litestar), Tornado, Robyn, and aiohttp already run an event loop, and baseroute awaits endpoints on it directly. A sync handler is called on that loop, so a slow sync handler blocks other requests just as a blocking call in an async handler would. Starlette users may expect sync handlers to run in a thread pool; baseroute does not do that, because Flask and Falcon WSGI users would pay for a thread hop they do not need.

WSGI frameworks (Flask, Falcon WSGI) call handlers in a worker thread with no loop. There, each request runs in its own short-lived event loop. For streaming responses the loop stays open while the server pulls chunks, so async generators work on WSGI servers too. Flask websockets run the handler's loop on the connection's thread, and `flask-sock`'s blocking calls are made directly inside it; that is safe because nothing else shares that loop.

Middleware and websocket handlers must be async because they await `call_next` or the socket. Plain handlers can stay sync. Annotating a parameter as `bytes`, `dict`, `FormData`, or `UploadFile` lets a sync handler receive the body without awaiting it, because baseroute reads the body before calling the handler.

## Where frameworks still differ

baseroute hides most differences, but it cannot add capabilities a framework does not expose:

- Tornado and Robyn read the whole request body before any handler runs, so `request.stream()` yields one chunk there.
- Robyn parses multipart bodies itself and keeps neither the raw body nor the field names of files, so uploads are keyed by filename. Robyn websockets also lack path parameters, request headers, and close codes.
- `falcon.App` speaks WSGI, which has no websocket support at all.
- Quart cancels a websocket handler when the client disconnects instead of letting `receive` report it, so the handler never sees `WebSocketDisconnect` or the close code.
- Flask has no built-in websockets; baseroute uses `flask-sock`, which works with the development server and some production servers but not every WSGI server.

The [reference](reference.md#framework-support) lists these per framework. When a difference matters for one route, `request.native` and `ws.native` give access to the framework's own objects.
