from aiohttp import WSMsgType, web

from ..exceptions import WebSocketDisconnect
from ..requests import Request
from ..responses import StreamingResponse
from ..router import CompiledRoute, CompiledWebSocket
from ..websocket import WebSocket


def _client(native: web.BaseRequest) -> tuple[str, int | None] | None:
    peer = native.get_extra_info("peername")
    return (peer[0], peer[1]) if isinstance(peer, tuple) else None


class AiohttpWebSocket(WebSocket):
    """`native` is the aiohttp WebSocketResponse, prepared on accept; `request` is the request that opened it."""

    def __init__(self, request: web.Request):
        super().__init__(
            str(request.url), path_params=request.match_info, headers=request.headers.items(), client=_client(request), native=web.WebSocketResponse()
        )
        self.request = request

    async def _accept(self) -> None:
        await self.native.prepare(self.request)

    async def _receive(self) -> str | bytes:
        message = await self.native.receive()
        if message.type in (WSMsgType.TEXT, WSMsgType.BINARY):
            return message.data
        raise WebSocketDisconnect(self.native.close_code or 1000, message.extra if isinstance(message.extra, str) else "")

    async def _send(self, data: str | bytes) -> None:
        try:
            if isinstance(data, str):
                await self.native.send_str(data)
            else:
                await self.native.send_bytes(data)
        except ConnectionResetError:
            raise WebSocketDisconnect(self.native.close_code or 1000) from None

    async def _close(self, code: int, reason: str) -> None:
        # a connection rejected before accept is accepted first, so the client gets the close code and reason
        if not self.native.prepared:
            await self.native.prepare(self.request)
        await self.native.close(code=code, message=reason.encode())


def _http(route: CompiledRoute):
    async def handler(native: web.Request) -> web.StreamResponse:
        request = Request(
            native.method,
            str(native.url),
            path_params=native.match_info,
            headers=native.headers.items(),
            client=_client(native),
            stream=native.content.iter_any(),
            native=native,
        )
        response = await route.dispatch(request)
        if not isinstance(response, StreamingResponse):
            return web.Response(body=response.body, status=response.status, headers=response.headers.multi_items())
        out = web.StreamResponse(status=response.status, headers=response.headers.multi_items())
        await out.prepare(native)
        async for chunk in response.body_iterator():
            await out.write(chunk)
        await out.write_eof()
        return out

    return handler


def _websocket(route: CompiledWebSocket):
    async def handler(native: web.Request) -> web.WebSocketResponse:
        ws = AiohttpWebSocket(native)
        await route.dispatch(ws)
        return ws.native

    return handler


def apply(app: web.Application, routes: list[CompiledRoute], sockets: list[CompiledWebSocket]) -> None:
    for route in routes:
        resource = app.router.add_resource(route.pattern.render("aiohttp"))
        handler = _http(route)
        for method in route.methods:
            resource.add_route(method, handler)
        if "GET" in route.methods and "HEAD" not in route.methods:
            resource.add_route("HEAD", handler)
    for socket in sockets:
        app.router.add_get(socket.pattern.render("aiohttp"), _websocket(socket), allow_head=False)
