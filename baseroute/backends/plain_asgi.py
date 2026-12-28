"""A plain ASGI app serving a router, for any ASGI server, with no framework."""

from typing import Any

from ..exceptions import WebSocketDisconnect
from ..responses import FileResponse, Response, dumps
from ..router import CompiledMount, CompiledRoute, CompiledWebSocket
from ._asgi import PATHSEND, ASGIApp, ASGIRequest, ASGIWebSocket, dispatch_mounts, pathsend, send_response
from ._routes import Routes

_JSON_HEADERS = [(b"content-type", b"application/json")]


class PlainASGIWebSocket(ASGIWebSocket):
    """A websocket on the ASGI messages themselves."""

    def __init__(self, scope: Any, receive: Any, send: Any, path_params: dict):
        super().__init__(scope, send, path_params)
        self._receive_message = receive
        self._gone = False

    async def _accept(self) -> None:
        # the server's first message is the connection request, which accepting answers
        await self._receive_message()
        await self._send_message({"type": "websocket.accept"})

    async def _receive(self) -> str | bytes:
        message = await self._receive_message()
        if message["type"] == "websocket.disconnect":
            self._gone = True
            raise WebSocketDisconnect(message.get("code", 1000), message.get("reason") or "")
        return message["text"] if message.get("text") is not None else message["bytes"]

    async def _send(self, data: str | bytes) -> None:
        try:
            await self._send_message({"type": "websocket.send", "text": data} if isinstance(data, str) else {"type": "websocket.send", "bytes": data})
        except OSError:
            # what servers raise for a client that has gone
            self._gone = True
            raise WebSocketDisconnect(1006) from None

    async def _close(self, code: int, reason: str) -> None:
        if not self._gone:
            await super()._close(code, reason)


def _route_path(scope: Any) -> str:
    """The path below the root path, which servers like uvicorn include in `path`."""
    path, root_path = scope["path"], scope.get("root_path", "")
    if root_path and path.startswith(root_path) and path[len(root_path) : len(root_path) + 1] in ("", "/"):
        return path[len(root_path) :] or "/"
    return path


def _wrap(native: tuple) -> ASGIRequest:
    scope, receive, _, path_params = native
    return ASGIRequest(scope, receive, path_params)


async def _respond(response: Response, native: tuple) -> None:
    scope, receive, send, _ = native
    if isinstance(response, FileResponse) and PATHSEND in scope.get("extensions", {}):
        await pathsend(response)(scope, None, send)
    else:
        await send_response(response, scope, send, receive)
    if response.background is not None:
        await response.background()


def _json(data: dict | list, native: tuple) -> bytes:
    # sent by the app, which awaits the route's call
    return dumps(data)


async def _send_json(body: bytes, scope: Any, send: Any) -> None:
    headers = [*_JSON_HEADERS, (b"content-length", str(len(body)).encode("latin-1"))]
    await send({"type": "http.response.start", "status": 200, "headers": headers})
    await send({"type": "http.response.body", "body": b"" if scope["method"] == "HEAD" else body})


async def _lifespan(receive: Any, send: Any, on_shutdown: Any) -> None:
    while True:
        message = await receive()
        if message["type"] == "lifespan.startup":
            await send({"type": "lifespan.startup.complete"})
        elif message["type"] == "lifespan.shutdown":
            if on_shutdown is not None:
                await on_shutdown()
            await send({"type": "lifespan.shutdown.complete"})
            return


def app(routes: list[CompiledRoute], sockets: list[CompiledWebSocket], mounts: list[CompiledMount], on_shutdown: Any = None) -> ASGIApp:
    table = Routes(routes, sockets, _wrap, _respond, _json)

    async def asgi(scope: Any, receive: Any, send: Any) -> None:
        kind = scope["type"]
        if kind == "http":
            found = table.http(scope["method"], _route_path(scope))
            if isinstance(found, Response):
                await send_response(found, scope, send)
                return
            call, path_params = found
            body = await call((scope, receive, send, path_params))
            if body is not None:
                await _send_json(body, scope, send)
        elif kind == "websocket":
            match = table.websocket(_route_path(scope))
            if match is None:
                # closing before accepting refuses the connection, which servers answer with 403
                await send({"type": "websocket.close", "code": 1000, "reason": ""})
                return
            socket, path_params = match
            await socket.dispatch(PlainASGIWebSocket(scope, receive, send, path_params))
        elif kind == "lifespan":
            await _lifespan(receive, send, on_shutdown)

    return dispatch_mounts(mounts, asgi) if mounts else asgi
