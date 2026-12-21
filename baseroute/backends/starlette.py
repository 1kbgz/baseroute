from starlette.requests import Request as NativeRequest
from starlette.responses import Response as NativeResponse
from starlette.routing import Route, WebSocketRoute
from starlette.websockets import WebSocket as NativeWebSocket

from ..messages import Request
from ..router import CompiledRoute, CompiledWebSocket
from ..websocket import WebSocket, WebSocketDisconnect


class StarletteWebSocket(WebSocket):
    async def _accept(self) -> None:
        await self.native.accept()

    async def _receive(self) -> str | bytes:
        message = await self.native.receive()
        if message["type"] == "websocket.disconnect":
            raise WebSocketDisconnect(message.get("code", 1000))
        return message["text"] if message.get("text") is not None else message["bytes"]

    async def _send(self, data: str | bytes) -> None:
        if isinstance(data, str):
            await self.native.send_text(data)
        else:
            await self.native.send_bytes(data)

    async def _close(self, code: int) -> None:
        await self.native.close(code)


def _http(route: CompiledRoute):
    async def endpoint(native: NativeRequest) -> NativeResponse:
        request = Request(
            native.method,
            native.url.path,
            path_params=native.path_params,
            query=native.query_params.multi_items(),
            headers=native.headers.items(),
            body=await native.body(),
            native=native,
        )
        response = await route.dispatch(request)
        out = NativeResponse(response.body, response.status)
        for k, v in response.headers.multi_items():
            out.headers.append(k, v)
        return out

    return endpoint


def _websocket(route: CompiledWebSocket):
    async def endpoint(native: NativeWebSocket) -> None:
        ws = StarletteWebSocket(
            native.url.path,
            path_params=native.path_params,
            query=native.query_params.multi_items(),
            headers=native.headers.items(),
            native=native,
        )
        await route.dispatch(ws)

    return endpoint


def apply(app, routes: list[CompiledRoute], sockets: list[CompiledWebSocket]) -> None:
    for route in routes:
        app.router.routes.append(Route(route.pattern.render("starlette"), _http(route), methods=list(route.methods), include_in_schema=False))
    for socket in sockets:
        app.router.routes.append(WebSocketRoute(socket.pattern.render("starlette"), _websocket(socket)))
