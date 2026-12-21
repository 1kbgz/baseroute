import asyncio
import itertools

import flask

from ..messages import Request
from ..router import CompiledRoute, CompiledWebSocket
from ..websocket import WebSocket, WebSocketDisconnect

_ids = itertools.count()


class FlaskWebSocket(WebSocket):
    """Wraps a flask-sock connection. Its calls block, which is fine: each connection runs its own event loop in its own thread."""

    async def _accept(self) -> None:
        pass

    async def _receive(self) -> str | bytes:
        from simple_websocket import ConnectionClosed

        try:
            return self.native.receive()
        except ConnectionClosed as e:
            raise WebSocketDisconnect(e.reason or 1000) from None

    async def _send(self, data: str | bytes) -> None:
        from simple_websocket import ConnectionClosed

        try:
            self.native.send(data)
        except ConnectionClosed as e:
            raise WebSocketDisconnect(e.reason or 1000) from None

    async def _close(self, code: int) -> None:
        self.native.close(reason=code)


def _http(route: CompiledRoute):
    def view(**path_params):
        native = flask.request
        request = Request(
            native.method,
            native.path,
            path_params=path_params,
            query=native.args.items(multi=True),
            headers=native.headers.items(),
            body=native.get_data(),
            native=native,
        )
        response = asyncio.run(route.dispatch(request))
        return flask.Response(response.body, response.status, response.headers.multi_items())

    return view


def _websocket(route: CompiledWebSocket):
    def view(native, **path_params):
        ws = FlaskWebSocket(
            flask.request.path,
            path_params=path_params,
            query=flask.request.args.items(multi=True),
            headers=flask.request.headers.items(),
            native=native,
        )
        asyncio.run(route.dispatch(ws))

    return view


def apply(app: flask.Flask, routes: list[CompiledRoute], sockets: list[CompiledWebSocket]) -> None:
    for route in routes:
        app.add_url_rule(route.pattern.render("flask"), f"baseroute_{next(_ids)}", _http(route), methods=list(route.methods))
    if sockets:
        try:
            from flask_sock import Sock
        except ImportError:
            raise ImportError("websocket routes on Flask need flask-sock: pip install baseroute[flask]") from None
        sock = app.extensions.get("baseroute_sock") or app.extensions.setdefault("baseroute_sock", Sock(app))
        for socket in sockets:
            view = _websocket(socket)
            view.__name__ = f"baseroute_{next(_ids)}"
            sock.route(socket.pattern.render("flask"))(view)
