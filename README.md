# baseroute

Write request handlers, websocket handlers, and middleware once, then apply them to any Python web framework

[![Build Status](https://github.com/1kbgz/baseroute/actions/workflows/build.yaml/badge.svg?branch=main&event=push)](https://github.com/1kbgz/baseroute/actions/workflows/build.yaml)
[![codecov](https://codecov.io/gh/1kbgz/baseroute/branch/main/graph/badge.svg)](https://codecov.io/gh/1kbgz/baseroute)
[![License](https://img.shields.io/github/license/1kbgz/baseroute)](https://github.com/1kbgz/baseroute)
[![PyPI](https://img.shields.io/pypi/v/baseroute.svg)](https://pypi.python.org/pypi/baseroute)

## Overview

baseroute lets you write HTTP handlers, websocket handlers, and middleware once and apply them to FastAPI, Starlette, Litestar, Flask, Quart, Tornado, Robyn, Falcon, or aiohttp, or serve them with no framework as a plain ASGI or WSGI app. Requests, responses, forms, uploads, cookies, streaming, server-sent events, errors, middleware for HTTP and websockets, CORS, sessions, API key and OAuth 2.0 bearer authentication, and OAuth browser login all use framework-neutral types, and a small Rust core parses and converts path parameters so routes match the same URLs on every framework. Type annotations validate parameters and bodies with pydantic or msgspec and describe each route in an OpenAPI document, with Swagger UI and ReDoc pages.

```python
from pydantic import BaseModel

from baseroute import Router, WebSocket

router = Router(prefix="/api")


class Item(BaseModel):
    name: str
    price: float


@router.middleware
async def tag(request, call_next):
    response = await call_next(request)
    response.headers["x-served-by"] = "baseroute"
    return response


@router.get("/items/{item_id:int}")
def get_item(item_id: int, q: str | None = None):
    return {"id": item_id, "q": q}


@router.post("/items", status=201)
def create_item(item: Item) -> Item:
    return item


@router.websocket("/ws")
async def echo(ws: WebSocket):
    async for message in ws:
        await ws.send(message)
```

A router records routes without touching a framework. `router.apply(app)` registers them on an app and returns it:

```python
from fastapi import FastAPI
from flask import Flask

from baseroute import OpenAPI

fastapi_app = router.apply(FastAPI())
flask_app = router.apply(Flask(__name__), openapi=OpenAPI(title="Items"))
```

FastAPI and Robyn list the routes in their own `/docs`, and Litestar in its own `/schema` pages; on Flask, `openapi=` serves `/openapi.json`, `/docs`, and `/redoc`.

`router.mcp()` serves [MCP tools](docs/src/how-to/mcp.md) for AI assistants from the same router, on every framework.

Install with the extras for the frameworks you use, plus `pydantic` or `msgspec` for model validation, for example `pip install "baseroute[fastapi,flask,pydantic]"`.

## Supported frameworks

| Framework                          | App passed to `apply`                    | Extra       |
| ---------------------------------- | ---------------------------------------- | ----------- |
| FastAPI                            | `fastapi.FastAPI`                        | `fastapi`   |
| Starlette                          | `starlette.applications.Starlette`       | `starlette` |
| Litestar                           | `litestar.Litestar`                      | `litestar`  |
| Flask (websockets with flask-sock) | `flask.Flask`                            | `flask`     |
| Quart                              | `quart.Quart`                            | `quart`     |
| Tornado                            | `tornado.web.Application`                | `tornado`   |
| Robyn                              | `robyn.Robyn`                            | `robyn`     |
| Falcon (WSGI)                      | `falcon.App`                             | `falcon`    |
| Falcon (ASGI)                      | `falcon.asgi.App`                        | `falcon`    |
| aiohttp                            | `aiohttp.web.Application`                | `aiohttp`   |
| No framework (ASGI or WSGI)        | none: `router.asgi()` or `router.wsgi()` | none        |

[Running on each framework](docs/src/how-to/frameworks.md) has a complete example for each one, and [Framework support](docs/src/reference/frameworks.md) lists what each supports and where they differ.

## Documentation

[Serve one router from FastAPI and Flask](docs/src/tutorial.md) walks through a first app. The [how-to guides](docs/src/how-to.md) cover [reading requests](docs/src/how-to/requests.md), [sending responses](docs/src/how-to/responses.md), [errors](docs/src/how-to/errors.md), [authentication](docs/src/how-to/authentication.md), [sessions and login](docs/src/how-to/sessions.md), [middleware](docs/src/how-to/middleware.md), [websockets](docs/src/how-to/websockets.md), [organizing routes](docs/src/how-to/routing.md), [each framework](docs/src/how-to/frameworks.md), [MCP tools](docs/src/how-to/mcp.md), and [OpenAPI and docs pages](docs/src/how-to/openapi.md). The [reference](docs/src/reference.md) lists every type and the [benchmark results](docs/src/reference/benchmarks.md), and [About baseroute](docs/src/explanation.md) explains the design.

> [!NOTE]
> This library was generated using [copier](https://copier.readthedocs.io/en/stable/) from the [Base Python Project Template repository](https://github.com/python-project-templates/base).
