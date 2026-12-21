# How-to guides

These guides assume you have a `Router` and know how to apply it to an app (the [tutorial](tutorial.md) covers that). Each section solves one task. The examples start from:

```python
from baseroute import Router

router = Router()
```

For every class and parameter mentioned here, see the [reference](reference.md).

## Reading requests

### How to read path and query parameters

Name a handler parameter after the path parameter or query parameter you want. Annotate query parameters with `int`, `float`, or `bool` to have them converted, and give a default to make them optional:

```python
@router.get("/users/{user_id:int}/posts")
def list_posts(user_id: int, page: int = 1, drafts: bool = False, tag: str | None = None):
    return {"user": user_id, "page": page, "drafts": drafts, "tag": tag}
```

A path value that does not match its converter returns 404. A missing required query parameter, or one that fails conversion, returns 400. For repeated keys such as `?tag=a&tag=b`, read `request.query.getall("tag")`.

### How to read a JSON body

Annotate a parameter as `dict` or `list` to receive the decoded JSON body. Invalid JSON returns 400:

```python
@router.post("/items")
def create_item(item: dict):
    return item, 201
```

In an async handler you can also call `await request.json()`, `await request.body()`, or `await request.text()`.

### How to accept form posts and file uploads

Annotate a parameter as `FormData` to receive every field, or as `UploadFile` to receive the file sent under that field name:

```python
from baseroute import FormData, UploadFile


@router.post("/reports")
async def upload_report(form: FormData, report: UploadFile):
    data = await report.read()
    return {"title": form["title"], "filename": report.filename, "bytes": len(data)}
```

This works for both `application/x-www-form-urlencoded` and `multipart/form-data` bodies. If the `report` field is missing or is not a file, the request gets a 400 response. Give the parameter a default of `None` to make it optional. Other content types return 415.

### How to process a large body without loading it into memory

Iterate over `request.stream()` in an async handler:

```python
from baseroute import Request


@router.post("/ingest")
async def ingest(request: Request):
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
    return {"bytes": total}
```

A body can be streamed once. Tornado and Robyn read the whole body before baseroute sees it, so on those frameworks the stream yields one chunk.

### How to read cookies, headers, and the client address

```python
@router.get("/whoami")
def whoami(request: Request):
    return {
        "session": request.cookies.get("session"),
        "agent": request.headers.get("user-agent"),
        "client": request.client.host if request.client else None,
        "url": str(request.url),
    }
```

Header lookups ignore case. `request.client.port` is `None` on frameworks that do not report it.

## Sending responses

### How to set the status code and headers

Return a tuple of `(body, status)` or `(body, status, headers)`, or build a `Response` yourself:

```python
from baseroute import HTTPStatus, JSONResponse


@router.post("/jobs")
def start_job():
    return {"id": 7}, HTTPStatus.ACCEPTED, {"location": "/jobs/7"}


@router.get("/jobs/{job_id:int}")
def get_job(job_id: int):
    return JSONResponse({"id": job_id, "state": "running"}, headers={"cache-control": "no-store"})
```

Returning `None` sends 204 No Content.

### How to set and delete cookies

```python
from baseroute import Response


@router.post("/login")
def login():
    response = Response("signed in")
    response.set_cookie("session", "abc123", httponly=True, secure=True, max_age=3600)
    return response


@router.post("/logout")
def logout():
    response = Response("signed out")
    response.delete_cookie("session")
    return response
```

### How to redirect

```python
from baseroute import RedirectResponse


@router.get("/old-path")
def moved():
    return RedirectResponse("/new-path", status=301)
```

The default status is 307, which keeps the request method.

### How to send a file

```python
from baseroute import FileResponse


@router.get("/exports/latest")
def latest_export():
    return FileResponse("/var/exports/latest.csv", filename="export.csv")
```

The file is read in 64 KiB chunks. `filename` makes browsers download it under that name; leave it out to display the file inline. The content type is guessed from the file extension unless you pass `media_type`.

### How to stream a response

Return a `StreamingResponse` wrapping a generator or async generator of `str` or `bytes`:

```python
import asyncio

from baseroute import StreamingResponse


@router.get("/countdown")
def countdown():
    async def numbers():
        for n in range(5, 0, -1):
            yield f"{n}\n"
            await asyncio.sleep(1)

    return StreamingResponse(numbers(), media_type="text/plain")
```

### How to push server-sent events

Return an `EventSourceResponse`. Yield `ServerSentEvent` objects to set the event name, id, or retry interval, or yield plain values to send them as `data` (non-string values are sent as JSON):

```python
from baseroute import EventSourceResponse, ServerSentEvent


@router.get("/progress")
def progress():
    async def events():
        for percent in (25, 50, 75, 100):
            yield {"percent": percent}
            await asyncio.sleep(0.5)
        yield ServerSentEvent("done", event="complete")

    return EventSourceResponse(events())
```

## Handling errors

### How to return an error from anywhere in a request

Raise an `HTTPException` subclass from a handler or middleware. A string detail becomes the text body; any other detail is sent as JSON:

```python
from baseroute import NotFound, TooManyRequests

ITEMS = {1: "widget"}


@router.get("/catalog/{item_id:int}")
def get_catalog_item(item_id: int):
    if item_id not in ITEMS:
        raise NotFound({"error": f"no item {item_id}"})
    return {"id": item_id, "name": ITEMS[item_id]}


@router.get("/expensive")
def expensive():
    raise TooManyRequests("slow down", headers={"retry-after": "30"})
```

For a status without a named class, raise `HTTPException(status, detail)`. Middleware outside the raising point still sees the error response, so headers added by middleware are still sent.

## Middleware

### How to require authentication for a group of routes

Put the routes on their own router, register the middleware there, and include it:

```python
from baseroute import Unauthorized

admin = Router()


@admin.middleware
async def require_token(request, call_next):
    if request.headers.get("authorization") != "Bearer secret":
        raise Unauthorized()
    request.state["user"] = "admin"
    return await call_next(request)


@admin.get("/stats")
def stats(request: Request):
    return {"user": request.state["user"]}


router.include(admin, prefix="/admin")
```

Middleware on `router` itself would run for every route, including the admin ones, and would run before `require_token`.

### How to change every response

```python
import time


@router.middleware
async def timing(request, call_next):
    start = time.perf_counter()
    response = await call_next(request)
    response.headers["server-timing"] = f"app;dur={(time.perf_counter() - start) * 1000:.1f}"
    return response
```

Middleware must be an `async def`. It may return a `Response` or anything a handler may return.

## Websockets

### How to handle a websocket

```python
from baseroute import WebSocket


@router.websocket("/ws/chat/{room}")
async def chat(ws: WebSocket, room: str, user: str = "anonymous"):
    await ws.send_json({"joined": room, "user": user})
    async for message in ws:
        await ws.send(f"{user}: {message}")
```

The loop ends when the client disconnects. Path and query parameters work as they do for HTTP handlers. Robyn does not support path parameters on websocket routes.

### How to reject or close a websocket with a code

Raise `WebSocketException`, or call `close` with a code from `WebSocketClose`:

```python
from baseroute import WebSocketClose, WebSocketException


@router.websocket("/ws/private")
async def private(ws: WebSocket, token: str = ""):
    if token != "secret":
        raise WebSocketException(WebSocketClose.POLICY_VIOLATION, "bad token")
    await ws.send_text("welcome")
    await ws.close(WebSocketClose.GOING_AWAY, "server restarting")
```

Robyn closes the connection without sending a code or reason.

## Frameworks

### How to apply a router to each framework

Call `router.apply(app)` after creating the app. It returns the app, and the framework's own routes and middleware keep working:

| Framework     | Code                                            | Extra to install                       |
| ------------- | ----------------------------------------------- | -------------------------------------- |
| FastAPI       | `app = router.apply(FastAPI())`                 | `baseroute[fastapi]`                   |
| Starlette     | `app = router.apply(Starlette())`               | `baseroute[starlette]`                 |
| Flask         | `app = router.apply(Flask(__name__))`           | `baseroute[flask]` (adds `flask-sock`) |
| Tornado       | `app = router.apply(tornado.web.Application())` | `baseroute[tornado]`                   |
| Robyn         | `app = router.apply(Robyn(__file__))`           | `baseroute[robyn]`                     |
| Falcon (WSGI) | `app = router.apply(falcon.App())`              | `baseroute[falcon]`                    |
| Falcon (ASGI) | `app = router.apply(falcon.asgi.App())`         | `baseroute[falcon]`                    |

Run the app the way you normally run that framework: uvicorn for FastAPI, Starlette, and Falcon ASGI; any WSGI server for Flask and Falcon WSGI (websockets on Flask need a server supported by `flask-sock`, such as the development server or gunicorn); `app.listen(port)` for Tornado; `app.start()` for Robyn. `falcon.App` has no websocket support, so applying a router with websocket routes to it raises `ValueError`.

### How to serve the same routes from two apps

Apply one router to each app. Routes, middleware, and included routers are resolved separately for each call, so the apps do not share state through baseroute:

```python
from fastapi import FastAPI
from flask import Flask

public = router.apply(FastAPI())
internal = router.apply(Flask(__name__))
```

### How to mount routes under a prefix

Give the router a prefix, or pass one to `include`:

```python
v1 = Router(prefix="/v1")
v1.get("/status")(lambda: "ok")

api = Router(prefix="/api")
api.include(v1)
api.include(v1, prefix="/latest")
```

This serves `/api/v1/status` and `/api/latest/v1/status`.
