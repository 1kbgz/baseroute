import asyncio
import itertools

import quart
from werkzeug.datastructures import Headers

from ..datastructures import Address, QueryParams
from ..exceptions import WebSocketDisconnect
from ..requests import Request
from ..responses import FileResponse, Response, StreamingResponse, dumps
from ..router import CompiledMount, CompiledRoute, CompiledWebSocket
from ..websocket import WebSocket
from ._asgi import dispatch_mounts

_ids = itertools.count()


def _headers(native) -> list[tuple[str, str]]:
    # quart's own headers gain a made-up Remote-Addr entry, so read the ones the client sent
    return [(k.decode("latin1"), v.decode("latin1")) for k, v in native.scope["headers"]]


class QuartWebSocket(WebSocket):
    """Wraps quart's websocket. Quart cancels the handler when the client disconnects, so `_receive` never raises."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        close = self.native._close

        # quart refuses a second close, and a handler given `native` may have closed it already
        async def noting_close(code: int, reason: str) -> None:
            self.closed = True
            await close(code, reason)

        self.native._close = noting_close

    async def _accept(self) -> None:
        await self.native.accept()

    async def _receive(self) -> str | bytes:
        return await self.native.receive()

    async def _send(self, data: str | bytes) -> None:
        try:
            await self.native.send(data)
        except OSError:
            # the server's error for a client that has gone, which quart before 0.23 lets through
            raise WebSocketDisconnect(1006) from None

    async def _close(self, code: int, reason: str) -> None:
        # a cancelled handler means the client is gone, and there is nothing left to close
        task = asyncio.current_task()
        if not (task and task.cancelling()):
            await self.native.close(code, reason)


class QuartRequest(Request):
    """Reads the url, headers and client from quart's request when first used."""

    def __init__(self, native):
        self.native = native
        self.method = native.method
        self.path_params = native.view_args
        self.state = {}
        self._stream = native.body

    def _read_url(self) -> str:
        return self.native.url

    def _read_headers(self):
        return _headers(self.native)

    def _read_query(self) -> QueryParams:
        return QueryParams(self.native.scope["query_string"].decode())

    def _read_client(self) -> Address | None:
        client = self.native.scope.get("client")
        return Address(*client) if client else None

    def _read_root_path(self) -> str:
        return self.native.root_path


async def _respond(response: Response, native) -> quart.Response:
    if response.background is not None:
        # quart has no hook after sending; its background tasks start alongside the response
        background = response.background

        # quart runs a callable that is not a coroutine function in a thread
        async def run() -> None:
            await background()

        quart.current_app.add_background_task(run)
    if isinstance(response, FileResponse):
        response = await response._in_memory()
    body = response.body_iterator() if isinstance(response, StreamingResponse) else response.body
    return quart.Response(body, response.status, Headers(response.headers.multi_items()))


def _json(data: dict | list, native) -> quart.Response:
    return quart.Response(dumps(data), 200, Headers([("content-type", "application/json")]))


def _http(route: CompiledRoute):
    endpoints = route.direct(QuartRequest, _respond, _json)

    async def view(**path_params):
        native = quart.request._get_current_object()  # ty: ignore[missing-attribute]
        return await endpoints[native.method](native)

    return view


def _websocket(route: CompiledWebSocket):
    async def view(**path_params):
        native = quart.websocket._get_current_object()  # ty: ignore[missing-attribute]
        ws = QuartWebSocket(
            native.url,
            path_params=path_params,
            headers=_headers(native),
            client=native.scope.get("client"),
            root_path=native.root_path,
            native=native,
        )
        await route.dispatch(ws)

    return view


def mount(app: quart.Quart, mounts: list[CompiledMount]) -> None:
    # quart's way to add ASGI middleware; the mounts are matched before quart's own routing
    app.asgi_app = dispatch_mounts(mounts, app.asgi_app)  # ty: ignore[invalid-assignment]


def apply(app: quart.Quart, routes: list[CompiledRoute], sockets: list[CompiledWebSocket]) -> None:
    for route in routes:
        app.add_url_rule(route.pattern.render("flask"), f"baseroute_{next(_ids)}", _http(route), methods=list(route.methods))
    for socket in sockets:
        app.add_websocket(socket.pattern.render("flask"), f"baseroute_{next(_ids)}", _websocket(socket))


def on_shutdown(app: quart.Quart, hook) -> None:
    """Run `hook` before the app's own shutdown functions."""

    @app.while_serving
    async def serving():
        yield
        await hook()
