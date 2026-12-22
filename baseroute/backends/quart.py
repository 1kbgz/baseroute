import asyncio
import itertools

import quart
from werkzeug.datastructures import Headers

from ..requests import Request
from ..responses import FileResponse, StreamingResponse
from ..router import CompiledRoute, CompiledWebSocket
from ..websocket import WebSocket

_ids = itertools.count()


def _headers(native) -> list[tuple[str, str]]:
    # quart's own headers gain a made-up Remote-Addr entry, so read the ones the client sent
    return [(k.decode("latin1"), v.decode("latin1")) for k, v in native.scope["headers"]]


class QuartWebSocket(WebSocket):
    """Wraps quart's websocket. Quart cancels the handler when the client disconnects, so `_receive` never raises."""

    async def _accept(self) -> None:
        await self.native.accept()

    async def _receive(self) -> str | bytes:
        return await self.native.receive()

    async def _send(self, data: str | bytes) -> None:
        await self.native.send(data)

    async def _close(self, code: int, reason: str) -> None:
        # a cancelled handler means the client is gone, and there is nothing left to close
        task = asyncio.current_task()
        if not (task and task.cancelling()):
            await self.native.close(code, reason)


def _http(route: CompiledRoute):
    async def view(**path_params):
        native = quart.request._get_current_object()  # ty: ignore[missing-attribute]
        request = Request(
            native.method,
            native.url,
            path_params=path_params,
            headers=_headers(native),
            client=native.scope.get("client"),
            stream=native.body,
            native=native,
        )
        response = await route.dispatch(request)
        if isinstance(response, FileResponse):
            response = await response._in_memory()
        body = response.body_iterator() if isinstance(response, StreamingResponse) else response.body
        return quart.Response(body, response.status, Headers(response.headers.multi_items()))

    return view


def _websocket(route: CompiledWebSocket):
    async def view(**path_params):
        native = quart.websocket._get_current_object()  # ty: ignore[missing-attribute]
        ws = QuartWebSocket(native.url, path_params=path_params, headers=_headers(native), client=native.scope.get("client"), native=native)
        await route.dispatch(ws)

    return view


def apply(app: quart.Quart, routes: list[CompiledRoute], sockets: list[CompiledWebSocket]) -> None:
    for route in routes:
        app.add_url_rule(route.pattern.render("flask"), f"baseroute_{next(_ids)}", _http(route), methods=list(route.methods))
    for socket in sockets:
        app.add_websocket(socket.pattern.render("flask"), f"baseroute_{next(_ids)}", _websocket(socket))
