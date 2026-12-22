from starlette.requests import Request as NativeRequest
from starlette.responses import Response as NativeResponse, StreamingResponse as NativeStreamingResponse
from starlette.routing import Route, WebSocketRoute
from starlette.types import ASGIApp
from starlette.websockets import WebSocket as NativeWebSocket

from ..exceptions import WebSocketDisconnect
from ..requests import Request
from ..responses import FileResponse, StreamingResponse
from ..router import CompiledRoute, CompiledWebSocket
from ..websocket import WebSocket
from ._asgi import PATHSEND, pathsend


class StarletteWebSocket(WebSocket):
    async def _accept(self) -> None:
        await self.native.accept()

    async def _receive(self) -> str | bytes:
        message = await self.native.receive()
        if message["type"] == "websocket.disconnect":
            raise WebSocketDisconnect(message.get("code", 1000), message.get("reason") or "")
        return message["text"] if message.get("text") is not None else message["bytes"]

    async def _send(self, data: str | bytes) -> None:
        if isinstance(data, str):
            await self.native.send_text(data)
        else:
            await self.native.send_bytes(data)

    async def _close(self, code: int, reason: str) -> None:
        await self.native.close(code, reason or None)


def _http(route: CompiledRoute):
    async def endpoint(native: NativeRequest) -> ASGIApp:
        request = Request(
            native.method,
            str(native.url),
            path_params=native.path_params,
            headers=native.headers.items(),
            client=native.client,
            stream=native.stream(),
            native=native,
        )
        response = await route.dispatch(request)
        if isinstance(response, FileResponse):
            if PATHSEND in native.scope.get("extensions", {}):
                return pathsend(response)
            response = await response._in_memory()
        if isinstance(response, StreamingResponse):
            out = NativeStreamingResponse(response.body_iterator(), response.status)
        else:
            out = NativeResponse(response.body, response.status)
        for k, v in response.headers.multi_items():
            out.headers.append(k, v)
        return out

    return endpoint


def _websocket(route: CompiledWebSocket):
    async def endpoint(native: NativeWebSocket) -> None:
        ws = StarletteWebSocket(str(native.url), path_params=native.path_params, headers=native.headers.items(), client=native.client, native=native)
        await route.dispatch(ws)

    return endpoint


def merge_openapi(app, routes: list[CompiledRoute]) -> bool:
    """Add the routes to FastAPI's own OpenAPI document. Plain Starlette has none."""
    if not any(cls.__module__.startswith("fastapi") for cls in type(app).__mro__):
        return False
    from ..openapi import build_paths, merge_schema

    original = app.openapi

    def openapi() -> dict:
        if not app.openapi_schema:
            merge_schema(original(), build_paths(routes))
        return app.openapi_schema

    app.openapi = openapi
    app.openapi_schema = None
    return True


def apply(app, routes: list[CompiledRoute], sockets: list[CompiledWebSocket]) -> None:
    for route in routes:
        app.router.routes.append(Route(route.pattern.render("starlette"), _http(route), methods=list(route.methods), include_in_schema=False))
    for socket in sockets:
        app.router.routes.append(WebSocketRoute(socket.pattern.render("starlette"), _websocket(socket)))
