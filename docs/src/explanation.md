# About baseroute

This page discusses why baseroute is built the way it is: why routers are lazy, why every framework receives untyped routes, how types become validation and API docs, how authentication works on every event loop model, where the frameworks still differ, and what baseroute costs per request.

## Routers describe, apps execute

Most Python web frameworks register a route the moment the decorator runs: `@app.get` needs an `app`. That ties every handler to one framework and to one application object, and it makes the order of registration matter.

A baseroute `Router` is a description instead. Decorators append entries to a list, `include` appends a reference to another router, and `middleware` appends to the router's own middleware list. Nothing is resolved until `apply` (or `compile`) walks the tree. Because of this, a middleware registered after `include` still applies to the included routes, the same router can be applied to a FastAPI app for production and a Flask app for an internal tool, and a library can ship a router without knowing which framework its users run.

The cost is that mistakes such as a duplicate route surface at `apply` time rather than at import time. Malformed path templates are still rejected when the decorator runs, since that check needs no other routes.

## What apply does

`apply` first compiles the router into framework-neutral endpoints:

1. Prefixes are joined and each route's middleware stack is collected, outer routers first.
1. Each handler's signature is inspected once to decide where every parameter comes from. Requests never pay for `inspect` again.
1. Routes with the same path are grouped, so a `GET` and a `DELETE` on `/items/{id}` become one endpoint that dispatches by method. Tornado and Falcon register one handler class per path, so grouping is what lets them host several baseroute handlers on one path. aiohttp, Robyn, and Tornado then call the endpoint for the request's method directly, without the grouped endpoint's lookup. A route without middleware has an endpoint that calls its handler with no middleware chain around it.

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

`OAuthBearer` has to fetch signing keys and call introspection endpoints, and the obvious way to do that is to keep one `httpx2.AsyncClient` for the life of the middleware. That breaks on Flask and Falcon WSGI, where requests run on several event loops, one for each request in flight: a client created during one request is tied to that request's loop and fails when a request on another loop uses it. So the middleware keeps only plain data between requests (the key set, the discovery document, and introspection answers) and opens a client for each fetch. Fetches are rare, because keys are cached for `cache_seconds`, so the cost of a new connection does not matter.

Caching keys raises the question of key rotation. When a token names a key that is not in the cached set, the server may have rotated keys, so the middleware fetches the set again. Anyone can send a token with a made-up key ID, so that refetch is limited to once every 30 seconds; otherwise each such request would also hit the authorization server.

Browser login uses the same rule for its own state: the login attempt (state, nonce, and PKCE verifier) lives in the session cookie instead of in server memory. A process-wide store would not be shared between workers or survive a restart, and it would need cleaning up after abandoned logins. The cookie is signed, not encrypted, which is enough because none of the three values is secret from the browser that holds them: they only have to match what comes back from the provider. The attempt is removed on the first callback, whatever its outcome, so a leaked callback URL cannot be replayed.

An unreachable authorization server gives 503 rather than 401. The token may well be valid, and telling a client its credentials are wrong would send it to log in again when retrying later is the right response.

## Sync and async

The core of baseroute is async: endpoints, middleware, and body access are coroutines. Each kind of framework runs that core differently.

ASGI frameworks (FastAPI, Starlette, Quart, Falcon ASGI, Litestar), Tornado, Robyn, and aiohttp already run an event loop, and baseroute awaits endpoints on it directly. Calling a sync handler on that loop would stop every other request until it returned, so baseroute runs sync handlers in a worker thread with `asyncio.to_thread`, as Starlette does. `to_thread` copies context variables, so values set by middleware are still visible in the handler. The other sync code that baseroute calls while serving a request runs the same way: a sync `APIKey` `verify` function, the sync iterables behind `StreamingResponse` and `EventSourceResponse`, which take one thread hop per item, and the file reads of a `FileResponse` the framework cannot send itself, one hop per 1 MiB chunk. Each hop costs tens of microseconds, so on those frameworks a `FileResponse` is slower per request than reading the file on the loop would be, but other requests keep being served while it reads. An async `verify` or an async generator skips the hop. A blocking call inside an async handler still blocks the loop.

WSGI frameworks (Flask, Falcon WSGI) call handlers in a worker thread with no loop. There, each request takes an idle event loop from a shared pool and runs it on the request's thread, and sync handlers, `verify` functions, and stream iterables are called directly on the request's thread. The server already gave the request a thread, so moving the handler to another one would add a hop and gain nothing. Offloading is the default, and only the WSGI code path turns it off, so a new backend for an async framework gets the thread pool without extra code.

Starting and closing an event loop takes tens of microseconds, more than baseroute's own work on a request, which is why loops are kept rather than created per request. A single loop in a background thread would also avoid that cost, but every request would then wait on a hand-off to that thread, and sync handlers could no longer run on the request's thread. Keeping one loop per thread would not work everywhere: Werkzeug's development server starts a thread for each connection and closes the connection after one response, so a loop per thread is a loop per request. A loop runs on whichever thread takes it, so the pool avoids both problems, and it grows to the largest number of requests that were in flight at once. Each request runs in a fresh copy of the thread's context, so context variables set in one request are not seen by the next, and tasks a request leaves running are cancelled when it finishes, as they would be if its loop were closed. For streaming responses the server pulls chunks on the same thread, so async generators work on WSGI servers too. If the server stops reading early, usually because the client left, the handler's generator is closed at once so its cleanup runs. A streaming response keeps its loop until its last chunk has been sent. Flask websockets also take a loop from the pool and run it on the connection's thread, and `flask-sock`'s blocking calls are made directly inside it; that is safe because the connection has the thread to itself.

File responses use the fastest way each framework has to send a file without changing the response: `sendfile` on aiohttp, `wsgi.file_wrapper` on WSGI servers, and `http.response.pathsend` on ASGI servers that offer it. The frameworks' own file response classes are not used. Several of them answer `Range` and conditional requests with 206, 304, or 416, and most add `etag`, `last-modified`, or `content-disposition` headers, each by its own rules, so using only the sending primitive keeps a `FileResponse` the same on every framework. Robyn's file serving is not used either: it reads the whole file into memory while holding the GIL, which for an async handler means on the event loop. Elsewhere baseroute reads the file in a worker thread. A file that fits in one chunk is read in one step and sent as a plain response, which frameworks send with less work than a stream. Tornado has no non-blocking way to send a file. Its `StaticFileHandler` reads the file on the event loop, which is faster while the file is in the page cache but stalls every other connection whenever a read waits on the disk, so baseroute keeps the reads in a worker thread there.

Middleware and websocket handlers must be async because they await `call_next` or the socket. Plain handlers can stay sync. Annotating a parameter as `bytes`, `dict`, `FormData`, or `UploadFile` lets a sync handler receive the body without awaiting it, because baseroute reads the body before calling the handler.

## Where frameworks still differ

baseroute hides most differences, but it cannot add capabilities a framework does not expose:

- Robyn's Rust server reads the whole request body before calling Python, so `request.stream()` yields one chunk there.
- Robyn parses multipart bodies itself and keeps neither the raw body nor the field names of files, so uploads are keyed by filename. Robyn websockets also lack path parameters, request headers, and close codes.
- `falcon.App` speaks WSGI, which has no websocket support at all.
- Quart cancels a websocket handler when the client disconnects instead of letting `receive` report it, so the handler never sees `WebSocketDisconnect` or the close code.
- Falcon ASGI notices a client disconnect only on its own server-sent events, so a streaming response keeps running after the client leaves until its iterable ends.
- Robyn sends every `StreamingResponse` chunked, without its `content-length`, and adds its own `cache-control`, `pragma`, `expires`, and `x-accel-buffering` headers.
- Flask has no built-in websockets; baseroute uses `flask-sock`, which works with the development server and some production servers but not every WSGI server.

The [reference](reference.md#framework-support) lists these per framework. When a difference matters for one route, `request.native` and `ws.native` give access to the framework's own objects.

## Performance

The question most people ask is what baseroute costs compared with writing the same handler in their framework. Two benchmarks in `benchmarks/` answer it: in-process timings of the work baseroute adds to a request, and an HTTP comparison of the same endpoints written natively and with baseroute on each framework. [How to run the benchmarks](how-to.md#how-to-run-the-benchmarks) shows how to run them.

### Where the time goes

A baseroute route is a native route whose handler converts the framework's request into a `Request`, awaits the compiled endpoint, and converts the `Response` back. Inside that, every request pays for:

- Building the `Request`: the method and the path parameters. The URL, headers, query, cookies, and client address are read from the framework's request only when first used, and the query from the framework's own query string or parsed copy where it has one.
- Converting path parameters in the Rust core. The framework has already matched the path with untyped parameters, so this is a second, small pass over the raw strings.
- Binding the handler's arguments. Reading a query parameter parses the query string in the Rust core, and a JSON body is validated straight from the bytes by pydantic or msgspec. When that fails, the body is parsed again with `json.loads` so that the 422 errors read the same whichever library validated it.
- Building the `Response`: encoding the result as JSON and creating a `Headers` object, which the adapter then copies into the framework's response.

On the machine described below, in microseconds per call (medians from `make benchmark`):

| Step                                                       | Time |
| ---------------------------------------------------------- | ---: |
| `PathPattern.convert`, one `int` and one `uuid` parameter  |  1.3 |
| `Request(...)` with five headers and a JSON body           |  0.8 |
| `Signature.bind`, path, query, and pydantic body parameter |  3.1 |
| `Signature.bind`, path, query, and msgspec body parameter  |  2.1 |
| `Item.model_validate_json` alone, for comparison           |  0.9 |
| `to_response` for a four-key dict                          |  1.7 |
| Full dispatch, no parameters                               |  2.8 |
| Full dispatch, path, query, and pydantic body parameter    |  6.8 |

The full dispatch numbers exclude the adapter's conversion to and from the framework's types. They also run without an event loop, since none of these coroutines suspend.

How much 3 to 7 microseconds matters depends on how much the framework spends per request on its own. On uvicorn and Tornado a native request costs about 100 to 150 microseconds end to end, so baseroute is within about 5% of native on most endpoints and at most 12% slower. Robyn and aiohttp handle a native request in about 50 and 30 microseconds, so the same Python work is a larger share: 5 to 9% on the plain and body endpoints, and 15 to 19% on the endpoint that reads a path and a query parameter. On Robyn these rows vary by about 10 points between runs.

FastAPI is the exception in the other direction: baseroute routes are faster than FastAPI's own. `apply` registers them as plain Starlette routes, so they skip FastAPI's dependency resolution and its response serialization, and baseroute's binding replaces FastAPI's validation rather than adding to it. Litestar routes are a few percent faster than native for a similar reason: the adapter sends a complete response through a small ASGI callable instead of Litestar's response pipeline.

Flask and Falcon WSGI pay one more cost. As described under [sync and async](#sync-and-async), every request runs an event loop from the pool until the response is ready, which a framework with a loop already running does not need to do. That costs about 15 microseconds in process. The development server the benchmark uses for them starts a thread for every connection and closes the connection after one response, so a loop kept per thread would be created and closed for every request, which costs about 100 microseconds more. That is why the pool is shared by all threads. Under load, the overhead is CPU time rather than threads waiting on the GIL: with 64 connections, the server's CPU time per request grows by about the same share as its throughput drops, and changing `sys.setswitchinterval` from 0.5 to 50 milliseconds does not move the results. These rows still move by tens of percent between runs, so read them as a direction, not a figure.

### Results on one machine

These numbers come from one laptop and are only useful relative to each other. Server and load generator ran on the same machine, so absolute requests per second are lower than on a server.

- Machine: Intel Core i7-1360P (12 cores, 16 threads), Linux 6.8, Python 3.12.3
- Versions: baseroute 0.1.0 (commit b1c679c), FastAPI 0.168.3, Starlette 1.11.2, Flask 3.1.3, Werkzeug 3.1.9, Quart 0.22.0, Tornado 6.6.2, Robyn 0.88.0, Falcon 4.4.0, aiohttp 3.14.5, Litestar 2.25.0, pydantic 2.14.4, uvicorn 0.58.0 with uvloop 0.22.1, oha 1.17.0
- Servers: uvicorn for FastAPI, Starlette, Quart, Falcon ASGI, and Litestar; Werkzeug's threaded development server for Flask and Falcon WSGI; Tornado's, Robyn's, and aiohttp's own servers, one process each
- Command: `make benchmark-http`, which is 5 seconds of load per endpoint after a 1 second warm-up, with 64 connections

The endpoints are `GET /plain`, which returns a small JSON object; `GET /items/42?q=blue`, which reads an `int` path parameter and a query parameter; and `POST /items`, which validates a two-field pydantic model from the JSON body. Native handlers do the same work with the framework's own tools and pydantic. Overhead is native requests per second divided by baseroute requests per second, minus one: the extra time per request when the server is saturated. A negative value means baseroute was faster.

| Framework   | Endpoint           | Native req/s | baseroute req/s | Overhead | p50 ms (native / baseroute) | p99 ms (native / baseroute) |
| ----------- | ------------------ | -----------: | --------------: | -------: | --------------------------: | --------------------------: |
| fastapi     | GET /plain         |        7,299 |           9,355 |     -22% |                 8.52 / 6.78 |               15.94 / 12.50 |
| fastapi     | GET /items/\{id}?q |        6,236 |           8,828 |     -29% |                10.82 / 7.57 |               17.70 / 12.29 |
| fastapi     | POST /items        |        5,653 |           7,615 |     -26% |                10.71 / 8.87 |               19.98 / 13.25 |
| starlette   | GET /plain         |       11,003 |          10,650 |      +3% |                 5.71 / 6.08 |               10.49 / 10.59 |
| starlette   | GET /items/\{id}?q |       10,004 |          10,027 |      -0% |                 6.18 / 6.63 |                11.40 / 9.57 |
| starlette   | POST /items        |        8,801 |           8,473 |      +4% |                 6.84 / 7.57 |               12.73 / 11.60 |
| flask       | GET /plain         |        1,384 |           1,534 |     -10% |               44.05 / 40.94 |               64.59 / 56.67 |
| flask       | GET /items/\{id}?q |        1,133 |           1,399 |     -19% |               59.97 / 45.32 |               68.12 / 57.47 |
| flask       | POST /items        |        1,143 |           1,288 |     -11% |               61.66 / 45.50 |               69.93 / 76.79 |
| quart       | GET /plain         |        5,245 |           5,221 |      +0% |               12.12 / 11.93 |               23.77 / 23.62 |
| quart       | GET /items/\{id}?q |        4,842 |           4,442 |      +9% |               13.13 / 14.50 |               24.56 / 26.03 |
| quart       | POST /items        |        4,502 |           4,405 |      +2% |               13.79 / 14.32 |               25.62 / 29.96 |
| tornado     | GET /plain         |        7,621 |           7,826 |      -3% |                 8.14 / 8.07 |               15.63 / 10.12 |
| tornado     | GET /items/\{id}?q |        7,117 |           6,874 |      +4% |                 8.86 / 9.21 |               14.61 / 10.81 |
| tornado     | POST /items        |        7,111 |           7,143 |      -0% |                 8.83 / 8.93 |                14.58 / 9.49 |
| robyn       | GET /plain         |       20,432 |          19,324 |      +6% |                 2.65 / 2.89 |                 6.74 / 6.98 |
| robyn       | GET /items/\{id}?q |       20,173 |          17,493 |     +15% |                 2.80 / 3.28 |                 6.19 / 7.55 |
| robyn       | POST /items        |       19,355 |          18,155 |      +7% |                 2.90 / 3.23 |                 6.80 / 6.72 |
| falcon      | GET /plain         |        2,189 |           1,581 |     +38% |               26.42 / 37.05 |               45.06 / 55.29 |
| falcon      | GET /items/\{id}?q |        2,359 |           1,292 |     +83% |               27.16 / 50.61 |               31.20 / 57.25 |
| falcon      | POST /items        |        2,169 |           1,231 |     +76% |               29.22 / 53.63 |               38.48 / 60.11 |
| falcon-asgi | GET /plain         |       11,012 |          10,650 |      +3% |                 5.53 / 6.25 |               10.55 / 10.58 |
| falcon-asgi | GET /items/\{id}?q |       10,751 |           9,638 |     +12% |                 5.93 / 5.98 |                9.94 / 12.04 |
| falcon-asgi | POST /items        |        8,882 |           8,579 |      +4% |                 7.02 / 7.81 |               13.64 / 12.28 |
| aiohttp     | GET /plain         |       32,871 |          31,360 |      +5% |                 1.92 / 2.03 |                 2.19 / 2.14 |
| aiohttp     | GET /items/\{id}?q |       29,856 |          25,021 |     +19% |                 2.13 / 2.52 |                 2.34 / 3.24 |
| aiohttp     | POST /items        |       23,108 |          21,205 |      +9% |                 2.72 / 2.95 |                 3.77 / 3.99 |
| litestar    | GET /plain         |        9,351 |           9,710 |      -4% |                 6.97 / 6.45 |               11.83 / 11.55 |
| litestar    | GET /items/\{id}?q |        8,733 |           9,196 |      -5% |                 7.36 / 7.04 |               11.64 / 12.12 |
| litestar    | POST /items        |        6,856 |           7,452 |      -8% |                10.05 / 8.63 |               14.43 / 14.43 |
