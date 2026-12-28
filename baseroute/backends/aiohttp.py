import asyncio
from collections.abc import AsyncGenerator, AsyncIterator
from functools import cached_property

from aiohttp import WSMsgType, web
from aiohttp.helpers import must_be_empty_body

from ..datastructures import Address, QueryParams
from ..exceptions import WebSocketDisconnect
from ..requests import Request
from ..responses import FileResponse, Response, StreamingResponse, dumps
from ..router import CompiledRoute, CompiledWebSocket
from ..websocket import WebSocket


def _client(native: web.BaseRequest) -> tuple[str, int | None] | None:
    peer = native.get_extra_info("peername")
    return (peer[0], peer[1]) if isinstance(peer, tuple) else None


class AiohttpRequest(Request):
    """Reads the url, headers, query, client and body from aiohttp's request when first used."""

    _opened = False

    def __init__(self, native: web.Request):
        self.native = native
        # converting the path makes a new dict, so aiohttp's is not copied
        self.path_params = native.match_info
        self.state = {}

    @cached_property
    def method(self) -> str:
        # read on first use: routes are registered per method, so most requests never need it
        return self.native.method

    def _read_url(self) -> str:
        return str(self.native.url)

    def _read_headers(self):
        return self.native.headers.items()

    def _read_query(self) -> QueryParams:
        return QueryParams(self.native.rel_url.raw_query_string)

    def _read_client(self) -> Address | None:
        client = _client(self.native)
        return Address(*client) if client else None

    def stream(self) -> AsyncIterator[bytes]:
        if not self._opened:
            self._opened = True
            self._stream = self.native.content.iter_any()
        return super().stream()

    async def body(self) -> bytes:
        # with a size limit, the body is read through `stream`, which counts it
        if not self._opened and self.max_body_size is None:
            self._opened = True
            self._body = await self.native.content.read()
        return await super().body()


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


async def _respond(response: Response, native: web.Request) -> web.StreamResponse:
    if response.background is None and not isinstance(response, StreamingResponse):
        # aiohttp copies the headers, so they are passed without a copy of their own
        return web.Response(body=response.body, status=response.status, headers=response.headers._items)
    # written here, so that background tasks start once the response is sent
    out = web.StreamResponse(status=response.status, headers=response.headers.multi_items())
    if not isinstance(response, StreamingResponse) and response.status >= 200 and response.status not in (204, 304):
        out.content_length = len(response.body)
    try:
        await out.prepare(native)
    except ConnectionError:
        # the client has left. aiohttp keeps the error, and with it the response, so the body is closed here
        if isinstance(response, StreamingResponse) and isinstance(response.content, AsyncGenerator):
            await response.content.aclose()
        raise
    # aiohttp would send the body of a HEAD response written here
    if not must_be_empty_body(native.method, response.status):
        if isinstance(response, FileResponse):
            await _send_file(native, out, response)
        elif isinstance(response, StreamingResponse):
            await _write(out, response)
        else:
            await out.write(response.body)
    await out.write_eof()
    if response.background is not None:
        await response.background()
    return out


_JSON = (("content-type", "application/json"),)


def _json(data: dict | list, native: web.Request) -> web.Response:
    return web.Response(body=dumps(data), headers=_JSON)


async def _write(out: web.StreamResponse, response: StreamingResponse) -> None:
    async for chunk in response.body_iterator():
        await out.write(chunk)


async def _send_file(native: web.Request, out: web.StreamResponse, response: FileResponse) -> None:
    # aiohttp's own FileResponse would also answer Range and conditional requests, which other frameworks do not
    loop = asyncio.get_running_loop()
    if (transport := native.transport) is None:
        raise ConnectionResetError("Connection lost")
    with await loop.run_in_executor(None, lambda: open(response.path, "rb")) as f:
        try:
            await loop.sendfile(transport, f)
        except NotImplementedError:
            # uvloop has no sendfile
            await _write(out, response)


def _websocket(route: CompiledWebSocket):
    async def handler(native: web.Request) -> web.WebSocketResponse:
        ws = AiohttpWebSocket(native)
        await route.dispatch(ws)
        return ws.native

    return handler


def apply(app: web.Application, routes: list[CompiledRoute], sockets: list[CompiledWebSocket]) -> None:
    for route in routes:
        resource = app.router.add_resource(route.pattern.render("aiohttp"))
        for method, handler in route.direct(AiohttpRequest, _respond, _json).items():
            resource.add_route(method, handler)
    for socket in sockets:
        app.router.add_get(socket.pattern.render("aiohttp"), _websocket(socket), allow_head=False)


def on_shutdown(app: web.Application, hook) -> None:
    """Run `hook` before the app's own cleanup."""

    async def serving(app: web.Application):
        yield
        await hook()

    app.cleanup_ctx.append(serving)
