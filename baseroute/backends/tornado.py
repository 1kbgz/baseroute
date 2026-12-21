import asyncio
from urllib.parse import parse_qsl

from tornado.web import Application, RequestHandler
from tornado.websocket import WebSocketClosedError, WebSocketHandler

from ..messages import Request
from ..router import CompiledRoute, CompiledWebSocket
from ..websocket import WebSocket, WebSocketDisconnect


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
            raise WebSocketDisconnect(self.native.close_code or 1000)
        return message

    async def _send(self, data: str | bytes) -> None:
        try:
            await self.native.write_message(data, binary=isinstance(data, bytes))
        except WebSocketClosedError:
            raise WebSocketDisconnect(self.native.close_code or 1000) from None

    async def _close(self, code: int) -> None:
        self.native.close(code)


def _http(route: CompiledRoute) -> type[RequestHandler]:
    async def handle(self: RequestHandler, **path_params: str) -> None:
        native = self.request
        request = Request(
            native.method or "GET",
            native.path,
            path_params=path_params,
            query=parse_qsl(native.query, keep_blank_values=True),
            headers=list(native.headers.get_all()),
            body=native.body,
            native=native,
        )
        response = await route.dispatch(request)
        self.set_status(response.status)
        self.clear_header("Content-Type")
        for k, v in response.headers.multi_items():
            self.add_header(k, v)
        self.finish(response.body or None)

    methods = {m.lower(): handle for m in route.methods}
    if "get" in methods:
        methods.setdefault("head", handle)
    return type("BaserouteHandler", (RequestHandler,), {"SUPPORTED_METHODS": tuple(m.upper() for m in methods), **methods})


def _websocket(route: CompiledWebSocket) -> type[WebSocketHandler]:
    class Handler(WebSocketHandler):
        def open(self, *args: str, **path_params: str) -> None:  # ty: ignore[incompatible-mutable-override]
            native = self.request
            self.ws = TornadoWebSocket(
                native.path,
                path_params=path_params,
                query=parse_qsl(native.query, keep_blank_values=True),
                headers=list(native.headers.get_all()),
                native=self,
            )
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
