import asyncio
from collections.abc import AsyncIterator
from contextlib import aclosing

from tornado.web import Application, RequestHandler, stream_request_body
from tornado.websocket import WebSocketClosedError, WebSocketHandler

from ..datastructures import Address
from ..exceptions import WebSocketDisconnect
from ..requests import Request
from ..responses import FileResponse, Response, StreamingResponse
from ..router import CompiledRoute, CompiledWebSocket
from ..websocket import WebSocket


class TornadoWebSocket(WebSocket):
    """Turns tornado's callback-style handler into a pull-style websocket via a queue."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.messages: asyncio.Queue[str | bytes | None] = asyncio.Queue()

    async def _accept(self) -> None:
        pass

    async def _receive(self) -> str | bytes:
        message = await self.messages.get()
        if message is None:
            raise WebSocketDisconnect(self.native.close_code or 1000, self.native.close_reason or "")
        return message

    async def _send(self, data: str | bytes) -> None:
        try:
            await self.native.write_message(data, binary=isinstance(data, bytes))
        except WebSocketClosedError:
            raise WebSocketDisconnect(self.native.close_code or 1000) from None

    async def _close(self, code: int, reason: str) -> None:
        self.native.close(code, reason or None)


# a body declared this small is read whole before the dispatch starts; tornado reads 64 KiB at a time anyway
_BUFFERED = 65536


class TornadoRequest(Request):
    """Reads the url, headers and client from tornado's request when first used."""

    def __init__(self, handler: RequestHandler, body: bytes | None, stream: AsyncIterator[bytes] | None):
        native = handler.request
        self.native = native
        self.method = native.method or "GET"
        self.path_params = dict(handler.path_kwargs)
        self.state = {}
        self._body = body
        self._stream = stream

    def _read_url(self) -> str:
        return self.native.full_url()

    def _read_headers(self):
        return list(self.native.headers.get_all())

    def _read_client(self) -> Address | None:
        return Address(self.native.remote_ip) if self.native.remote_ip else None


@stream_request_body
class _Handler(RequestHandler):
    """Starts the dispatch once the headers arrive and feeds it the body as tornado reads it, unless the body is small."""

    route: CompiledRoute
    response: "asyncio.Future[Response]"
    # the body read so far, when it is read whole before the dispatch
    parts: list[bytes] | None = None

    def prepare(self) -> None:
        headers = self.request.headers
        length = headers.get("Content-Length", "0")
        if "Transfer-Encoding" not in headers and length.isdigit() and int(length) <= _BUFFERED:
            self.parts = []
            return
        self.chunks: asyncio.Queue[bytes | None] = asyncio.Queue(1)
        request = TornadoRequest(self, None, self._stream())
        self.response = asyncio.ensure_future(self.route.endpoint(request.method)(request))

    async def _stream(self) -> AsyncIterator[bytes]:
        while (chunk := await self.chunks.get()) is not None:
            yield chunk

    async def _feed(self, chunk: bytes | None) -> None:
        # tornado reads no more of the body until this returns; chunks arriving after the dispatch finished are dropped
        put = asyncio.ensure_future(self.chunks.put(chunk))
        await asyncio.wait((put, self.response), return_when=asyncio.FIRST_COMPLETED)
        put.cancel()

    async def data_received(self, chunk: bytes) -> None:
        if self.parts is not None:
            self.parts.append(chunk)
        else:
            await self._feed(chunk)

    def on_connection_close(self) -> None:
        # the client left before sending the whole body, so the dispatch would wait for the rest forever
        if self.parts is None and not self.request._body_future.done():
            self.response.cancel()
        super().on_connection_close()

    def compute_etag(self) -> None:
        # tornado would hash every GET body for an Etag; no other backend sends one
        return None

    async def handle(self, **path_params: str) -> None:
        if self.parts is not None:
            request = TornadoRequest(self, b"".join(self.parts), None)
            response = await self.route.endpoint(request.method)(request)
        else:
            await self._feed(None)
            response = await self.response
        if isinstance(response, FileResponse):
            response = await response._in_memory()
        self.set_status(response.status)
        self.clear_header("Content-Type")
        for k, v in response.headers.multi_items():
            self.add_header(k, v)
        if isinstance(response, StreamingResponse):
            async with aclosing(response.body_iterator()) as chunks:
                async for chunk in chunks:
                    self.write(chunk)
                    await self.flush()
            self.finish()
        else:
            self.finish(response.body or None)


def _http(route: CompiledRoute) -> type[RequestHandler]:
    methods = {m.lower(): _Handler.handle for m in route.methods}
    if "get" in methods:
        methods.setdefault("head", _Handler.handle)
    return type("BaserouteHandler", (_Handler,), {"route": route, "SUPPORTED_METHODS": tuple(m.upper() for m in methods), **methods})


def _websocket(route: CompiledWebSocket) -> type[WebSocketHandler]:
    class Handler(WebSocketHandler):
        def open(self, *args: str, **path_params: str) -> None:  # ty: ignore[incompatible-mutable-override]
            native = self.request
            client = (native.remote_ip, None) if native.remote_ip else None
            self.ws = TornadoWebSocket(native.full_url(), path_params=path_params, headers=list(native.headers.get_all()), client=client, native=self)
            self.task = asyncio.ensure_future(route.dispatch(self.ws))

        def on_message(self, message: str | bytes) -> None:
            self.ws.messages.put_nowait(message)

        def on_close(self) -> None:
            self.ws.messages.put_nowait(None)

    return Handler


def apply(app: Application, routes: list[CompiledRoute], sockets: list[CompiledWebSocket]) -> None:
    handlers = [(r.pattern.render("tornado"), _http(r)) for r in routes]
    handlers += [(s.pattern.render("tornado"), _websocket(s)) for s in sockets]
    app.add_handlers(r".*", handlers)
