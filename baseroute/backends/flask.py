import contextlib
import itertools
from socket import SHUT_WR

import flask
from werkzeug.wsgi import wrap_file

from ..exceptions import WebSocketDisconnect
from ..requests import Request
from ..responses import FileResponse
from ..router import CompiledRoute, CompiledWebSocket
from ..websocket import WebSocket
from ._sync import read_chunks, run, run_response

_ids = itertools.count()


def _client(native) -> tuple[str, int | None] | None:
    if native.remote_addr is None:
        return None
    port = native.environ.get("REMOTE_PORT")
    return native.remote_addr, int(port) if port else None


class FlaskWebSocket(WebSocket):
    """Wraps a flask-sock connection. Its calls block, which is fine: the connection has its thread, and that thread's event loop, to itself."""

    async def _accept(self) -> None:
        pass

    async def _receive(self) -> str | bytes:
        from simple_websocket import ConnectionClosed

        try:
            return self.native.receive()
        except ConnectionClosed as e:
            raise WebSocketDisconnect(e.reason or 1000, e.message or "") from None

    async def _send(self, data: str | bytes) -> None:
        from simple_websocket import ConnectionClosed

        try:
            self.native.send(data)
        except ConnectionClosed as e:
            raise WebSocketDisconnect(e.reason or 1000, e.message or "") from None

    async def _close(self, code: int, reason: str) -> None:
        self.native.close(reason=code, message=reason or None)
        # the client waits for the server to end the connection, but werkzeug keeps it open until the client gives up
        with contextlib.suppress(OSError):
            self.native.sock.shutdown(SHUT_WR)


def _http(route: CompiledRoute):
    def view(**path_params):
        native = flask.request
        request = Request(
            native.method,
            native.url,
            path_params=path_params,
            headers=native.headers.items(),
            client=_client(native),
            stream=read_chunks(native.stream),
            native=native,
        )
        response, chunks = run_response(route.dispatch(request))
        if isinstance(response, FileResponse):
            # the server's wsgi.file_wrapper, when it has one, can send the file with sendfile
            body = wrap_file(native.environ, open(response.path, "rb"), response.chunk_size)  # noqa: SIM115 closed by the server
            return flask.Response(body, response.status, response.headers.multi_items(), direct_passthrough=True)
        return flask.Response(response.body if chunks is None else chunks, response.status, response.headers.multi_items())

    return view


def _websocket(route: CompiledWebSocket):
    def view(native, **path_params):
        request = flask.request
        ws = FlaskWebSocket(request.url, path_params=path_params, headers=request.headers.items(), client=_client(request), native=native)
        run(route.dispatch(ws))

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
