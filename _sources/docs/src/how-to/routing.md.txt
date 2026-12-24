# Organizing routes

These guides show how to arrange routers: under prefixes, in more than one app, and in front of another ASGI app. [Router](../reference/router.md) lists every method and how paths are joined.

## How to mount routes under a prefix

Give the router a prefix, or pass one to `include`:

```python
v1 = Router(prefix="/v1")
v1.get("/status")(lambda: "ok")

api = Router(prefix="/api")
api.include(v1)
api.include(v1, prefix="/latest")
```

This serves `/api/v1/status` and `/api/latest/v1/status`.

To tag every route of a router in the API docs, pass `tags` to `Router` or to `include`. `include` also takes `middleware`, which runs only around the included routes:

```python
api.include(admin, prefix="/admin", tags=["admin"], middleware=[APIKey({"admin-k3y": "admin"})])
```

A route with the path `/` is served at the prefix itself: `/api/v1`. To serve it at `/api/v1/` instead, as FastAPI does, create the router that holds the route with `trailing_slash=True`:

```python
last = Router(trailing_slash=True)
last.get("/")(lambda: ["a", "b"])

api = Router(prefix="/api/v1")
api.include(last, prefix="/last")
```

This serves `/api/v1/last/`. A request for `/api/v1/last` gets a redirect on FastAPI, Starlette, Flask, and Quart, the same route on Robyn and Litestar, and 404 elsewhere; the [reference](../reference/router.md#path-templates) lists each case.

## How to serve the same routes from two apps

Apply one router to each app. Routes, middleware, and included routers are resolved separately for each call, so the apps do not share state through baseroute:

```python
from fastapi import FastAPI
from flask import Flask

public = router.apply(FastAPI())
internal = router.apply(Flask(__name__))
```

## How to serve another ASGI app behind your middleware

Mount the app on a router. The router's middleware, such as authentication, runs for every request and websocket under the mount path before the app sees it:

```python
from fastapi import FastAPI
from starlette.staticfiles import StaticFiles

from baseroute import APIKey, Router

private = Router(prefix="/private", middleware=[APIKey({"key-1": "service"})])
private.mount("/files", StaticFiles(directory="files"))

app = private.apply(FastAPI())
```

A request for `/private/files/report.pdf` without a valid key gets 401; with one, `StaticFiles` serves `report.pdf`. Pass `middleware=[...]` to `mount` to add middleware for that app only.

Middleware can change the status and headers of the app's response, so `CORS` and `Sessions` work as they do for routes, but it cannot read or rewrite the body, which goes to the client as the app sends it. Mounts work on FastAPI, Starlette, Quart, Litestar, `falcon.asgi.App`, and the app from `router.asgi()`; applying a router with mounts to another framework raises `TypeError`.
