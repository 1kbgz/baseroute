# Responses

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

## Background tasks

`BackgroundTasks()`

| Member                               | Description                                                                                                        |
| ------------------------------------ | ------------------------------------------------------------------------------------------------------------------ |
| `add_task(func, /, *args, **kwargs)` | Queue `func(*args, **kwargs)`. `func` is sync or async.                                                            |
| `tasks`                              | The queued `(func, args, kwargs)` tuples, in order.                                                                |
| `await tasks()`                      | Call each queued function in order. A sync function runs where a sync handler would (see [Handlers](handlers.md)). |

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

## JSON encoding

`JSONResponse` encodes with [xorjson](https://pypi.org/project/xorjson/), a dependency wherever it has wheels: Linux with glibc, macOS on Apple silicon, and Windows. Python's `json` module encodes, with the same compact separators and without escaping non-ASCII characters, the values xorjson rejects (integers beyond 64 bits, dict keys that are not strings, and instances of `float` subclasses) and everything on platforms without xorjson. The two write these values differently:

| Value                                                | xorjson             | Python's `json`                |
| ---------------------------------------------------- | ------------------- | ------------------------------ |
| `float("nan")`, `float("inf")`, `float("-inf")`      | `null`              | `NaN`, `Infinity`, `-Infinity` |
| Floats between -0.0001 and 0.0001, such as `0.00001` | `0.00001`, `1.5e-7` | `1e-05`, `1.5e-07`             |

Both write the same value for every float. xorjson also encodes `uuid.UUID` values as strings and `enum.Enum` members as their values, which Python's `json` rejects. Datetimes, dataclasses, and other types that Python's `json` cannot encode raise `TypeError` with either encoder.

## File responses

`FileResponse` is sent with the framework's own file sending where there is one:

| Framework                    | How the file is sent                                                                                              |
| ---------------------------- | ----------------------------------------------------------------------------------------------------------------- |
| aiohttp                      | `loop.sendfile`; in chunks on event loops without it, such as uvloop                                              |
| Flask, `falcon.App`          | the server's `wsgi.file_wrapper` (gunicorn's uses `sendfile`); in chunks on servers without one, such as werkzeug |
| FastAPI, Starlette, Litestar | the `http.response.pathsend` ASGI extension when the server offers it (uvicorn does not); otherwise as Quart      |
| Quart, Falcon ASGI, Robyn    | a file no larger than one chunk as a plain response, read in one step; a larger file in chunks                    |
| Tornado                      | in chunks                                                                                                         |

Chunks are `FileResponse.chunk_size` bytes (1 MiB), each read in a worker thread on async frameworks and on the request's thread on WSGI. The file is opened by the first read and closed by the read that reaches its end, or as soon as the response stops early. On every framework the response has the status and headers baseroute set and the whole file: `Range`, `If-Modified-Since`, and `If-None-Match` are not answered, and no `etag`, `last-modified`, or `accept-ranges` header is added. A HEAD request gets the headers without the body. Robyn sends a file larger than one chunk without `content-length`, as it does every streaming response. A middleware that replaces a `FileResponse`, for example with a `StreamingResponse` over its `body_iterator()`, gets the chunked path.

## Cookies

`Response.set_cookie(key, value="", *, max_age=None, expires=None, path="/", domain=None, secure=False, httponly=False, samesite="lax")` adds a `set-cookie` header. `expires` is a timezone-aware `datetime` or seconds from now. `samesite` is `"lax"`, `"strict"`, `"none"`, or `None` to omit it.

`Response.delete_cookie(key, *, path="/", domain=None)` adds a `set-cookie` header that expires the cookie.

## ServerSentEvent

`ServerSentEvent(data=None, event=None, id=None, retry=None, comment=None)`, a dataclass. `encode()` returns the event in wire format. Non-string `data` is encoded as JSON, and multi-line data is split into several `data:` lines.
