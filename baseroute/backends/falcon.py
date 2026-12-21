import asyncio
from urllib.parse import parse_qsl

import falcon
import falcon.asgi

from ..messages import Request, Response
from ..router import CompiledRoute, CompiledWebSocket
from ..websocket import WebSocket, WebSocketDisconnect


class FalconWebSocket(WebSocket):
    async def _accept(self) -> None:
        await self.native.accept()

    async def _receive(self) -> str | bytes:
        # falcon only exposes typed receives (text or binary); read the raw event to accept either
        try:
            event = await self.native._receive()
        except falcon.WebSocketDisconnected as e:
            raise WebSocketDisconnect(e.code) from None
        return event["text"] if event.get("text") is not None else event["bytes"]

    async def _send(self, data: str | bytes) -> None:
        try:
            if isinstance(data, str):
                await self.native.send_text(data)
            else:
                await self.native.send_data(data)
        except falcon.WebSocketDisconnected as e:
            raise WebSocketDisconnect(e.code) from None

    async def _close(self, code: int) -> None:
        await self.native.close(code)


def _request(req, path_params: dict, body: bytes) -> Request:
    return Request(
        req.method,
        req.path,
        path_params=path_params,
        query=parse_qsl(req.query_string, keep_blank_values=True),
        headers=req.headers.items(),
        body=body,
        native=req,
    )


def _write(resp, response: Response) -> None:
    resp.status = response.status
    resp.data = response.body
    resp.content_type = None
    for k, v in response.headers.multi_items():
        resp.append_header(k, v)


def _wsgi_responder(route: CompiledRoute):
    def responder(self, req, resp, **path_params):
        _write(resp, asyncio.run(route.dispatch(_request(req, path_params, req.bounded_stream.read()))))

    return responder


def _asgi_responder(route: CompiledRoute):
    async def responder(self, req, resp, **path_params):
        _write(resp, await route.dispatch(_request(req, path_params, await req.stream.read())))

    return responder


def _websocket_responder(route: CompiledWebSocket):
    async def on_websocket(self, req, native, **path_params):
        ws = FalconWebSocket(
            req.path,
            path_params=path_params,
            query=parse_qsl(req.query_string, keep_blank_values=True),
            headers=req.headers.items(),
            native=native,
        )
        await route.dispatch(ws)

    return on_websocket


def apply(app: falcon.App, routes: list[CompiledRoute], sockets: list[CompiledWebSocket]) -> None:
    is_asgi = isinstance(app, falcon.asgi.App)
    if sockets and not is_asgi:
        raise ValueError("websocket routes need falcon.asgi.App; falcon.App (WSGI) has no websocket support")
    resources: dict[str, dict] = {}
    for route in routes:
        responder = _asgi_responder(route) if is_asgi else _wsgi_responder(route)
        methods = resources.setdefault(route.pattern.render("falcon"), {})
        methods.update({f"on_{m.lower()}": responder for m in route.methods})
        if "GET" in route.methods:
            methods.setdefault("on_head", responder)
    for socket in sockets:
        resources.setdefault(socket.pattern.render("falcon"), {})["on_websocket"] = _websocket_responder(socket)
    for path, methods in resources.items():
        app.add_route(path, type("BaserouteResource", (), methods)())
