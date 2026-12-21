"""One router, served by every supported backend. Run as `python apps.py <backend> <port>`."""

import sys

from baseroute import HTMLResponse, HTTPException, Request, Router, WebSocket

BACKENDS = ("fastapi", "starlette", "flask", "tornado", "robyn", "falcon", "falcon-asgi")


def build_router() -> Router:
    api = Router(prefix="/api")

    @api.middleware
    async def tag(request, call_next):
        response = await call_next(request)
        response.headers["x-baseroute"] = request.method
        return response

    @api.get("/items/{item_id:int}")
    async def get_item(item_id: int, q: str | None = None, limit: int = 10):
        return {"id": item_id, "q": q, "limit": limit}

    @api.delete("/items/{item_id:int}")
    def delete_item(item_id: int):
        return None

    @api.post("/items")
    def create_item(request: Request):
        return request.json(), 201, {"location": "/api/items/1"}

    @api.get("/files/{rest:path}")
    def files(rest: str):
        return rest

    @api.route("/echo", methods=["PUT", "PATCH"])
    def echo(request: Request):
        return {"method": request.method, "body": request.text, "header": request.headers.get("X-Test")}

    @api.get("/teapot")
    async def teapot():
        raise HTTPException(418, {"error": "teapot"})

    admin = Router()

    @admin.middleware
    async def auth(request, call_next):
        if request.headers.get("authorization") != "secret":
            raise HTTPException(401)
        return await call_next(request)

    @admin.get("/")
    def admin_index():
        return "admin"

    api.include(admin, prefix="/admin")

    router = Router()
    router.include(api)

    @router.get("/")
    def index():
        return HTMLResponse("<h1>baseroute</h1>")

    @router.websocket("/ws/echo")
    async def ws_echo(ws: WebSocket):
        async for message in ws:
            await ws.send(message)

    @router.websocket("/ws/json")
    async def ws_json(ws: WebSocket, name: str = "anon"):
        data = await ws.receive_json()
        await ws.send_json({"name": name, "data": data})

    return router


def make_app(backend: str):
    router = build_router()
    if backend == "fastapi":
        from fastapi import FastAPI

        app = FastAPI()
    elif backend == "starlette":
        from starlette.applications import Starlette

        app = Starlette()
    elif backend == "flask":
        from flask import Flask

        app = Flask(__name__)
    elif backend == "tornado":
        from tornado.web import Application

        app = Application()
    elif backend == "robyn":
        from robyn import Robyn

        app = Robyn(__file__)
    elif backend == "falcon":
        import falcon

        app = falcon.App()
        router = _without_websockets(router)
    elif backend == "falcon-asgi":
        import falcon.asgi

        app = falcon.asgi.App()
    else:
        raise ValueError(backend)
    return router.apply(app)


def _without_websockets(router: Router) -> Router:
    router._entries = [e for e in router._entries if not type(e).__name__.startswith("_WebSocket")]
    return router


def serve(backend: str, port: int) -> None:
    app = make_app(backend)
    if backend in ("fastapi", "starlette", "falcon-asgi"):
        import uvicorn

        uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
    elif backend in ("flask", "falcon"):
        from werkzeug.serving import run_simple

        run_simple("127.0.0.1", port, app, threaded=True)
    elif backend == "tornado":
        import asyncio

        async def main():
            app.listen(port, "127.0.0.1")
            await asyncio.Event().wait()

        asyncio.run(main())
    elif backend == "robyn":
        app.start(host="127.0.0.1", port=port)


if __name__ == "__main__":
    serve(sys.argv[1], int(sys.argv[2]))
