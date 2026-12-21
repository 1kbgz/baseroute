from robyn import Headers, Response as NativeResponse, Robyn
from robyn.ws import WebSocketDisconnect as NativeDisconnect

from ..messages import Request
from ..router import CompiledRoute, CompiledWebSocket
from ..websocket import WebSocket, WebSocketDisconnect


class RobynWebSocket(WebSocket):
    async def _accept(self) -> None:
        pass

    async def _receive(self) -> str | bytes:
        try:
            return await self.native._receive()
        except NativeDisconnect as e:
            raise WebSocketDisconnect(e.code) from None

    async def _send(self, data: str | bytes) -> None:
        if isinstance(data, str):
            await self.native.send_text(data)
        else:
            await self.native.send_bytes(data)

    async def _close(self, code: int) -> None:
        await self.native.close()


def _http(route: CompiledRoute):
    async def handler(request):
        body = request.body
        native_request = Request(
            request.method,
            request.url.path,
            path_params=request.path_params,
            query=request.query_params.multi_items(),
            headers=request.headers.multi_items(),
            body=body.encode() if isinstance(body, str) else bytes(body),
            native=request,
        )
        response = await route.dispatch(native_request)
        headers = Headers({})
        for k, v in response.headers.multi_items():
            headers.append(k, v)
        return NativeResponse(response.status, headers, description=response.body)

    return handler


def _websocket(route: CompiledWebSocket):
    async def handler(websocket):
        ws = RobynWebSocket(route.pattern.template, query=websocket.query_params.multi_items(), native=websocket)
        await route.dispatch(ws)

    return handler


def apply(app: Robyn, routes: list[CompiledRoute], sockets: list[CompiledWebSocket]) -> None:
    for route in routes:
        for method in route.methods:
            app.add_route(method, route.pattern.render("robyn"), _http(route))
    for socket in sockets:
        if socket.pattern.params:
            raise ValueError(f"Robyn websocket routes cannot have path parameters: {socket.pattern.template}")
        app.websocket(socket.pattern.template)(_websocket(socket))
