# Running on each framework

These guides show how to serve a router from each supported framework or from no framework, and how to run it behind a proxy. [Framework support](../reference/frameworks.md) lists what each framework supports and where they differ.

## How to apply a router to each framework

Call `router.apply(app)` after creating the app. It returns the app, and the framework's own routes and middleware keep working. Then run the app the way you normally run that framework.

Each example below applies this router, saved as `routes.py` next to the app:

```python
from baseroute import Router

router = Router()


@router.get("/items/{item_id:int}")
def get_item(item_id: int, q: str = ""):
    return {"id": item_id, "q": q}
```

Install baseroute with the framework's extra, save the app as `app.py`, and start the server with the command shown. Every example listens on port 8000, except Flask's development server, which uses port 5000. To check that the route is served, request it:

```bash
curl "http://127.0.0.1:8000/items/3?q=red"
```

```
{"id":3,"q":"red"}
```

### FastAPI

```bash
pip install "baseroute[fastapi]" uvicorn
```

```python
from fastapi import FastAPI

from routes import router

app = router.apply(FastAPI())
```

```bash
uvicorn app:app
```

FastAPI lists the route in its own API docs at `/docs`.

### Starlette

```bash
pip install "baseroute[starlette]" uvicorn
```

```python
from starlette.applications import Starlette

from routes import router

app = router.apply(Starlette())
```

```bash
uvicorn app:app
```

### Litestar

```bash
pip install "baseroute[litestar]" uvicorn
```

```python
from litestar import Litestar

from routes import router

app = router.apply(Litestar())
```

```bash
uvicorn app:app
```

Litestar lists the route in its own API docs at `/schema`.

### Quart

```bash
pip install "baseroute[quart]"
```

```python
from quart import Quart

from routes import router

app = router.apply(Quart(__name__))
```

```bash
hypercorn app:app
```

Quart installs hypercorn. uvicorn works too: `uvicorn app:app`.

### Falcon (ASGI)

```bash
pip install "baseroute[falcon]" uvicorn
```

```python
import falcon.asgi

from routes import router

app = router.apply(falcon.asgi.App())
```

```bash
uvicorn app:app
```

### Flask

```bash
pip install "baseroute[flask]"
```

```python
from flask import Flask

from routes import router

app = router.apply(Flask(__name__))
```

```bash
flask --app app run
```

The development server listens on port 5000, so request `http://127.0.0.1:5000/items/3?q=red`. Any WSGI server runs the app, for example `gunicorn app:app`. The `flask` extra also installs `flask-sock`, which serves websocket routes; websockets need a server that `flask-sock` supports, such as the development server or gunicorn.

### Falcon (WSGI)

```bash
pip install "baseroute[falcon]" gunicorn
```

```python
import falcon

from routes import router

app = router.apply(falcon.App())
```

```bash
gunicorn app:app
```

`falcon.App` has no websocket support, so applying a router with websocket routes to it raises `ValueError`. Use `falcon.asgi.App` for those.

### Tornado

```bash
pip install "baseroute[tornado]"
```

```python
import asyncio

from tornado.web import Application

from routes import router

app = router.apply(Application())


async def main():
    app.listen(8000)
    await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(main())
```

```bash
python app.py
```

### Robyn

```bash
pip install "baseroute[robyn]"
```

```python
from robyn import Robyn

from routes import router

app = router.apply(Robyn(__file__))

if __name__ == "__main__":
    app.start(host="127.0.0.1", port=8000)
```

```bash
python app.py
```

Robyn lists the route in its own API docs at `/docs`. To have Robyn encode JSON results, see [How to let Robyn encode JSON responses](#how-to-let-robyn-encode-json-responses).

### aiohttp

```bash
pip install "baseroute[aiohttp]"
```

```python
from aiohttp import web

from routes import router

app = router.apply(web.Application())

if __name__ == "__main__":
    web.run_app(app, port=8000)
```

```bash
python app.py
```

aiohttp freezes the router when the app starts, so apply the router before `web.run_app(app)` or `AppRunner.setup()`.

To serve the router with no framework at all, see [How to run a router without a framework](#how-to-run-a-router-without-a-framework). To add API docs on the frameworks that have none of their own, see [How to serve interactive API docs](api-docs.md#how-to-serve-interactive-api-docs).

## How to run a router without a framework

`router.asgi()` returns an ASGI app and `router.wsgi()` a WSGI app, each serving only the router's routes. Neither needs a web framework installed:

```python
from baseroute import OpenAPI, Router

router = Router()


@router.get("/items/{id:int}")
def item(id: int):
    return {"id": id}


app = router.asgi(openapi=OpenAPI(title="Items"))
```

Save it as `main.py` and serve `app` with any ASGI server, such as `uvicorn main:app`. For a WSGI server, such as `gunicorn main:app`, use `app = router.wsgi()`. `baseroute.asgi(router)` and `baseroute.wsgi(router)` do the same.

The ASGI app serves websocket routes and mounted ASGI apps too. WSGI has neither, so `router.wsgi()` raises `TypeError` for a router with websocket routes or mounts; serve that router with `router.asgi()`.

To test the routes without starting a server, pass the app to Starlette's `TestClient` or Werkzeug's `Client`:

```python
from starlette.testclient import TestClient

client = TestClient(router.asgi())
assert client.get("/items/3").json() == {"id": 3}
```

## How to let Robyn encode JSON responses

Robyn encodes the dicts and lists its own handlers return with orjson, which is faster than baseroute's encoding. To do the same for baseroute routes, pass `native_json=True` when you apply the router:

```python
from robyn import Robyn

app = router.apply(Robyn(__file__), native_json=True)
```

Use it when your handlers return plain JSON data. Robyn writes NaN and infinity as `null`, and answers 500 for integers beyond 64 bits, dict keys that are not strings, and `float` subclasses. Routes with middleware and results with a custom status or headers still use baseroute's encoding. [Robyn JSON encoding](../reference/frameworks.md#robyn-json-encoding) lists every difference.

## How to run behind a proxy that serves the app under a path

When a proxy serves the app at `https://example.com/inventory/`, keep the routes as they are and tell the server about the prefix in the form it expects:

- uvicorn (FastAPI, Starlette, Quart, Litestar): have the proxy strip `/inventory` from the path and run `uvicorn app:app --root-path /inventory`.
- gunicorn (Flask, Falcon): have the proxy pass the full path and run `SCRIPT_NAME=/inventory gunicorn app:app`. gunicorn moves the prefix from the path to `SCRIPT_NAME`.
- Any WSGI server: have the proxy strip the prefix and send `X-Forwarded-Prefix: /inventory`, and wrap the WSGI app in werkzeug's `ProxyFix` with `x_prefix=1`, for example `app.wsgi_app = ProxyFix(app.wsgi_app, x_prefix=1)` on Flask.

`request.root_path` is then `/inventory`, and `request.url` and `request.path` include it. Use it for links and redirects you build yourself:

```python
from baseroute import RedirectResponse, Request


@router.get("/old")
def old(request: Request):
    return RedirectResponse(f"{request.root_path}/items")
```

baseroute adds the prefix itself to the `OAuthLogin` redirects and callback URL, to the redirect from `login.required()`, and to the Swagger UI and ReDoc pages served for `OpenAPI`, whose document then lists `/inventory` under `servers`. FastAPI's own docs pages do the same.

Tornado, aiohttp, and Robyn have no root path setting. For those, have the proxy pass the full path and give the router the prefix, `Router(prefix="/inventory")`. Falcon's ASGI app does not remove the root path before matching routes; see [Root path](../reference/frameworks.md#root-path).
