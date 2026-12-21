# baseroute

Write request handlers, websocket handlers, and middleware once, then apply them to any Python web framework

[![Build Status](https://github.com/1kbgz/baseroute/actions/workflows/build.yaml/badge.svg?branch=main&event=push)](https://github.com/1kbgz/baseroute/actions/workflows/build.yaml)
[![codecov](https://codecov.io/gh/1kbgz/baseroute/branch/main/graph/badge.svg)](https://codecov.io/gh/1kbgz/baseroute)
[![License](https://img.shields.io/github/license/1kbgz/baseroute)](https://github.com/1kbgz/baseroute)
[![PyPI](https://img.shields.io/pypi/v/baseroute.svg)](https://pypi.python.org/pypi/baseroute)

## Overview

baseroute lets you write HTTP handlers, websocket handlers, and middleware once, against a small framework-neutral API, and then register them on an existing app. Supported frameworks:

| Framework           | HTTP | Websockets                                  |
| ------------------- | ---- | ------------------------------------------- |
| FastAPI / Starlette | yes  | yes                                         |
| Flask               | yes  | yes, with `flask-sock` (`baseroute[flask]`) |
| Tornado             | yes  | yes                                         |
| Robyn               | yes  | yes, without path parameters                |
| Falcon              | yes  | `falcon.asgi.App` only                      |

A `Router` only records what you declare. Nothing touches a framework until `router.apply(app)`, so routers can be composed in any order and applied to several apps.

```python
from baseroute import HTTPException, Request, Router, WebSocket

router = Router(prefix="/api")


@router.middleware
async def timing(request, call_next):
    response = await call_next(request)
    response.headers["x-served-by"] = "baseroute"
    return response


@router.get("/items/{item_id:int}")
async def get_item(item_id: int, q: str | None = None):
    return {"id": item_id, "q": q}


@router.post("/items")
def create_item(request: Request):
    return request.json(), 201


@router.websocket("/ws")
async def echo(ws: WebSocket):
    async for message in ws:
        await ws.send(message)
```

Then apply it to whichever app you have:

```python
from fastapi import FastAPI
from flask import Flask

router.apply(FastAPI())
router.apply(Flask(__name__))
```

### Paths

Path parameters use `{name}` or `{name:converter}`, where the converter is `str` (the default), `int`, `float`, `uuid`, or `path` (matches slashes, last segment only). The Rust core parses each template, renders it in the target framework's syntax, and converts the values. A value that fails conversion returns 404 on every framework.

### Handlers

Handlers may be sync or async. Arguments are filled by name:

- a parameter annotated `Request` (or named `request`) gets the request
- a parameter whose name matches a path parameter gets the converted value
- any other parameter is read from the query string, converted to `int`, `float`, or `bool` when annotated, and falls back to its default; a missing required value or a failed conversion returns 400

`Request` exposes `method`, `path`, `path_params`, `query`, `headers`, `body`, `text`, `json()`, a per-request `state` dict, and `native`, the framework's own request object. The body is read before the handler runs.

Return a `Response` (or `JSONResponse` / `HTMLResponse`), a `dict` or `list` for JSON, a `str` for text, `bytes`, `None` for 204, or a tuple of `(body, status)` or `(body, status, headers)`. Raise `HTTPException(status, detail)` to stop early from a handler or middleware.

### Middleware

Middleware is an async function taking `(request, call_next)`. It may return a response or any value a handler may return. Middleware registered on a router wraps that router's routes and every router included in it; the first registered runs outermost. Middleware applies to HTTP routes only.

```python
admin = Router()


@admin.middleware
async def require_token(request, call_next):
    if request.headers.get("authorization") != "secret":
        raise HTTPException(401)
    return await call_next(request)


@admin.get("/")
def dashboard():
    return "admin"


router.include(admin, prefix="/admin")
```

### Websockets

Websocket handlers must be async. baseroute accepts the connection before calling the handler and closes it after the handler returns. The handler receives a `WebSocket` with `receive`, `receive_text`, `receive_bytes`, `receive_json`, `send`, `send_text`, `send_bytes`, `send_json`, `close`, and async iteration over incoming messages, which ends when the client disconnects. Path and query parameters are injected the same way as for HTTP handlers.

> [!NOTE]
> This library was generated using [copier](https://copier.readthedocs.io/en/stable/) from the [Base Python Project Template repository](https://github.com/python-project-templates/base).
