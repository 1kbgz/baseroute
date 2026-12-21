"""One router, served by every supported backend. Run as `python apps.py <backend> <port>`."""

import asyncio
import sys
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, Field

from baseroute import (
    CORS,
    EventSourceResponse,
    FileResponse,
    FormData,
    Header,
    HTMLResponse,
    HTTPException,
    Identity,
    Middleware,
    NotFound,
    OpenAPI,
    Query,
    RedirectResponse,
    Request,
    Response,
    Router,
    ServerSentEvent,
    StreamingResponse,
    Unauthorized,
    UploadFile,
    WebSocket,
    WebSocketException,
)
from baseroute.router import _Include, _WebSocketRoute

BACKENDS = ("fastapi", "starlette", "flask", "tornado", "robyn", "falcon", "falcon-asgi")
HERE = Path(__file__)


class NewWidget(BaseModel):
    name: str
    size: int = Field(gt=0)


class Widget(NewWidget):
    id: int


class TokenAuth(Middleware):
    """Accepts `authorization: secret`, or `?token=secret` on websockets."""

    async def http(self, request, call_next):
        self.check(request, request.headers.get("authorization"))
        return await call_next(request)

    async def websocket(self, ws, call_next):
        self.check(ws, ws.query.get("token"))
        await call_next(ws)

    def check(self, conn, token):
        if token != "secret":
            raise Unauthorized()
        conn.identity = Identity("alice", frozenset({"read"}), scheme="token")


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
        if item_id == 0:
            raise NotFound()

    @api.post("/items")
    def create_item(item: dict):
        return item, 201, {"location": "/api/items/1"}

    @api.get("/files/{rest:path}")
    def files(rest: str):
        return rest

    @api.route("/echo", methods=["PUT", "PATCH"])
    async def echo(request: Request):
        return {"method": request.method, "body": await request.text(), "header": request.headers.get("X-Test")}

    @api.get("/teapot")
    async def teapot():
        raise HTTPException(418, {"error": "teapot"})

    @api.get("/whoami")
    def whoami(request: Request):
        url = request.url
        return {"path": request.path, "query": url.query, "host": url.hostname, "client": request.client.host if request.client else None}

    @api.get("/cookies")
    def cookies(request: Request):
        response = Response(request.cookies.get("session", "none"))
        response.set_cookie("session", "abc", httponly=True)
        response.set_cookie("theme", "dark")
        return response

    @api.get("/old")
    def old():
        return RedirectResponse("/api/items/1")

    @api.get("/stream")
    def stream():
        async def chunks():
            for i in range(3):
                await asyncio.sleep(0)
                yield f"chunk{i};"

        return StreamingResponse(chunks(), media_type="text/plain")

    @api.get("/events")
    def events():
        return EventSourceResponse([ServerSentEvent("hello", event="greeting", id="1"), {"n": 2}])

    @api.get("/download")
    def download():
        return FileResponse(HERE, filename="apps.py")

    @api.post("/upload")
    async def upload(form: FormData):
        out = {}
        for key, value in form.multi_items():
            out[key] = [value.filename, value.content_type, len(await value.read())] if isinstance(value, UploadFile) else value
        return out

    @api.post("/count")
    async def count(request: Request):
        return {"bytes": sum([len(chunk) async for chunk in request.stream()])}

    admin = Router()

    @admin.middleware
    async def auth(request, call_next):
        if request.headers.get("authorization") != "secret":
            raise Unauthorized()
        return await call_next(request)

    @admin.get("/")
    def admin_index():
        return "admin"

    api.include(admin, prefix="/admin")

    cors = Router(prefix="/cors", middleware=[CORS(["https://app.example"], allow_methods=["GET", "PUT"], allow_headers=["x-token"])])

    @cors.get("/data")
    def cors_data():
        return {"ok": True}

    @cors.put("/data")
    def cors_put():
        return {"put": True}

    secure = Router(prefix="/secure", middleware=[TokenAuth()])

    @secure.get("/me")
    def me(identity: Identity):
        return {"subject": identity.subject, "scopes": sorted(identity.scopes)}

    @secure.websocket("/ws")
    async def secure_ws(ws: WebSocket, identity: Identity):
        await ws.send_text(f"hello {identity.subject}")

    typed = Router(prefix="/typed")

    @typed.post("/widgets", status=201, tags=["widgets"])
    def create_widget(widget: NewWidget, x_request_id: Annotated[str, Header()] = "") -> Widget:
        return Widget(id=1, **widget.model_dump())

    @typed.get("/widgets/{widget_id:int}", response_model=Widget, tags=["widgets"])
    def get_widget(widget_id: int, size: Annotated[int, Query(description="widget size")] = 3):
        return {"id": widget_id, "name": "w", "size": size, "internal": "hidden"}

    router = Router()
    router.include(api)
    router.include(cors)
    router.include(secure)
    router.include(typed)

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

    @router.websocket("/ws/reject")
    async def ws_reject(ws: WebSocket):
        raise WebSocketException(4001, "go away")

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
    return router.apply(app, openapi=OpenAPI(title="baseroute tests"))


def _without_websockets(router: Router) -> Router:
    router._entries = [e for e in router._entries if not isinstance(e, _WebSocketRoute)]
    for entry in router._entries:
        if isinstance(entry, _Include):
            _without_websockets(entry.router)
    return router


def serve(backend: str, port: int) -> None:
    app = make_app(backend)
    if backend in ("fastapi", "starlette", "falcon-asgi"):
        import uvicorn

        uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
    elif backend in ("flask", "falcon"):
        import socket

        from werkzeug.serving import run_simple

        # http.server looks up the fully qualified host name on bind, which can hang for a long time on macOS runners
        def getfqdn(name: str = "") -> str:
            return name or "localhost"

        setattr(socket, "getfqdn", getfqdn)  # noqa: B010
        run_simple("127.0.0.1", port, app, threaded=True)
    elif backend == "tornado":

        async def main():
            app.listen(port, "127.0.0.1")
            await asyncio.Event().wait()

        asyncio.run(main())
    elif backend == "robyn":
        app.start(host="127.0.0.1", port=port)


if __name__ == "__main__":
    serve(sys.argv[1], int(sys.argv[2]))
