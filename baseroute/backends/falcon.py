import functools

import falcon
import falcon.asgi
from falcon.app_helpers import CloseableStreamIterator

from ..datastructures import Address, QueryParams, from_latin1
from ..exceptions import WebSocketDisconnect
from ..requests import Request
from ..responses import FileResponse, Response, StreamingResponse, dumps
from ..router import CompiledMount, CompiledRoute, CompiledWebSocket
from ..websocket import WebSocket
from ._asgi import dispatch_mounts
from ._sync import AfterClose, LazyChunks, WSGIRequest, run_response


class FalconWebSocket(WebSocket):
    async def _accept(self) -> None:
        await self.native.accept()

    async def _receive(self) -> str | bytes:
        # falcon only exposes typed receives (text or binary); read the raw event to accept either
        try:
            event = await self.native._receive()
        except falcon.WebSocketDisconnected as e:
            raise WebSocketDisconnect(e.code) from None
        return event["text"] if event.get("text") is not None else event["bytes"]

    async def _send(self, data: str | bytes) -> None:
        try:
            if isinstance(data, str):
                await self.native.send_text(data)
            else:
                await self.native.send_data(data)
        except falcon.WebSocketDisconnected as e:
            raise WebSocketDisconnect(e.code) from None

    async def _close(self, code: int, reason: str) -> None:
        await self.native.close(code, reason or None)


def _client(req) -> tuple[str, int | None] | None:
    if not req.remote_addr:
        return None
    port = req.scope.get("client", (None, None))[1] if hasattr(req, "scope") else req.env.get("REMOTE_PORT")
    return req.remote_addr, int(port) if port else None


class FalconRequest(Request):
    """Reads the url, headers and client from falcon's request when first used."""

    def __init__(self, req, path_params: dict, stream):
        self.native = req
        self.method = req.method
        self.path_params = path_params
        self.state = {}
        self._stream = stream

    def _read_url(self) -> str:
        return self.native.url

    def _read_headers(self):
        return self.native.headers.items()

    def _read_query(self) -> QueryParams:
        if hasattr(self.native, "scope"):
            # falcon.asgi has decoded it as UTF-8
            return QueryParams(self.native.query_string)
        return QueryParams(from_latin1(self.native.env.get("QUERY_STRING", "")))

    def _read_client(self) -> Address | None:
        client = _client(self.native)
        return Address(*client) if client else None

    def _read_root_path(self) -> str:
        # SCRIPT_NAME on falcon.App, the scope's root_path on falcon.asgi.App
        return self.native.root_path


def _write(resp, response: Response) -> None:
    resp.status = response.status
    resp.content_type = None
    for k, v in response.headers.multi_items():
        resp.append_header(k, v)


class FalconWSGIRequest(WSGIRequest, FalconRequest):
    pass


def _wsgi_input(req):
    # bounded_stream needs a content length; servers that de-chunk input mark it as terminated instead
    if req.content_length is None and req.env.get("wsgi.input_terminated"):
        return req.stream
    return req.bounded_stream


def _wsgi_request(native) -> Request:
    req, _, path_params = native
    return FalconWSGIRequest(req, path_params, LazyChunks(_wsgi_input, req))


async def _wsgi_respond(response: Response, native) -> Response:
    # streaming and file responses are sent after the event loop step, by the responder
    return response


def _wsgi_responder(route: CompiledRoute):
    calls = route.direct(_wsgi_request, _wsgi_respond, _json)

    def responder(self, req, resp, **path_params):
        response, chunks = run_response(calls[req.method]((req, resp, path_params)))
        if response is None:
            # a plain dict or list result, already written by `_json`
            return
        _write(resp, response)
        if isinstance(response, FileResponse):
            # falcon drops the body of a HEAD response without closing it, so the file is only opened for a body;
            # the server's wsgi.file_wrapper, when it has one, can send it with sendfile
            if req.method != "HEAD":
                wrap = req.env.get("wsgi.file_wrapper", CloseableStreamIterator)
                resp.stream = wrap(open(response.path, "rb"), response.chunk_size)  # noqa: SIM115 closed by the server
        elif chunks is None:
            resp.data = response.body
        else:
            resp.stream = chunks
        if response.background is not None:
            req.env[_BACKGROUND] = response.background

    return responder


_BACKGROUND = "baseroute.background"


def _run_background(app: falcon.App) -> None:
    # falcon drops the body of HEAD, 204 and 304 responses without closing it, so the tasks run when the server
    # closes the body falcon.App returns, which it does for every response once it is sent
    base = type(app)
    if getattr(base, "_baseroute_background", False):
        return

    def __call__(self, env, start_response):
        body = base.__call__(self, env, start_response)
        background = env.get(_BACKGROUND)
        return body if background is None else AfterClose(body, background)

    app.__class__ = type(base.__name__, (base,), {"__slots__": (), "__call__": __call__, "_baseroute_background": True})


def _asgi_request(native) -> Request:
    req, _, path_params = native
    return FalconRequest(req, path_params, req.stream)


async def _asgi_respond(response: Response, native) -> None:
    resp = native[1]
    if response.background is not None:
        resp.schedule(response.background)
    if isinstance(response, FileResponse):
        response = await response._in_memory()
    _write(resp, response)
    if isinstance(response, StreamingResponse):
        resp.stream = response.body_iterator()
    else:
        resp.data = response.body


def _json(data: dict | list, native) -> None:
    resp = native[1]
    resp.content_type = "application/json"
    resp.data = dumps(data)


def _asgi_responder(route: CompiledRoute):
    calls = route.direct(_asgi_request, _asgi_respond, _json)

    async def responder(self, req, resp, **path_params):
        await calls[req.method]((req, resp, path_params))

    return responder


def _websocket_responder(route: CompiledWebSocket):
    async def on_websocket(self, req, native, **path_params):
        ws = FalconWebSocket(
            req.url, path_params=path_params, headers=req.headers.items(), client=_client(req), root_path=req.root_path, native=native
        )
        await route.dispatch(ws)

    return on_websocket


def mount(app: falcon.App, mounts: list[CompiledMount]) -> None:
    if not isinstance(app, falcon.asgi.App):
        raise TypeError("mounted ASGI apps need falcon.asgi.App; falcon.App (WSGI) cannot serve them")
    base = type(app)
    dispatch = dispatch_mounts(mounts, functools.partial(base.__call__, app))

    # falcon has no hook for ASGI middleware, and servers look up __call__ on the class, so the app becomes an instance
    # of a subclass that matches the mounts before falcon's own routing
    async def __call__(self, scope, receive, send) -> None:
        await dispatch(scope, receive, send)

    app.__class__ = type(base.__name__, (base,), {"__slots__": (), "__call__": __call__})


def apply(app: falcon.App, routes: list[CompiledRoute], sockets: list[CompiledWebSocket]) -> None:
    is_asgi = isinstance(app, falcon.asgi.App)
    if sockets and not is_asgi:
        raise ValueError("websocket routes need falcon.asgi.App; falcon.App (WSGI) has no websocket support")
    resources: dict[str, dict] = {}
    for route in routes:
        responder = _asgi_responder(route) if is_asgi else _wsgi_responder(route)
        methods = resources.setdefault(route.pattern.render("falcon"), {})
        methods.update({f"on_{m.lower()}": responder for m in route.methods})
        if "GET" in route.methods:
            methods.setdefault("on_head", responder)
    for socket in sockets:
        resources.setdefault(socket.pattern.render("falcon"), {})["on_websocket"] = _websocket_responder(socket)
    for path, methods in resources.items():
        app.add_route(path, type("BaserouteResource", (), methods)())
    if not is_asgi:
        _run_background(app)


def on_shutdown(app: falcon.App, hook) -> None:
    """Run `hook` before the shutdown methods of the app's own middleware. WSGI has no shutdown event."""
    if not isinstance(app, falcon.asgi.App):
        return

    class Shutdown:
        async def process_shutdown(self, scope, event) -> None:
            await hook()

    app.add_middleware(Shutdown())
