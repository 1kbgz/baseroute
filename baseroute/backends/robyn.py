from urllib.parse import unquote_plus, urlencode

from robyn import Headers, Request as NativeRequest, Response as NativeResponse, Robyn, StreamingResponse as NativeStreamingResponse
from robyn.ws import WebSocketDisconnect as NativeDisconnect

from ..datastructures import Address, FormData, QueryParams, UploadFile
from ..exceptions import WebSocketDisconnect
from ..requests import Request
from ..responses import FileResponse, StreamingResponse
from ..router import CompiledRoute, CompiledWebSocket, HTTPEndpoint
from ..websocket import WebSocket


class RobynWebSocket(WebSocket):
    async def _accept(self) -> None:
        pass

    async def _receive(self) -> str | bytes:
        # robyn's public receives are typed; the raw one returns text or bytes as sent
        try:
            return await self.native._receive()
        except NativeDisconnect as e:
            raise WebSocketDisconnect(e.code, e.reason) from None

    async def _send(self, data: str | bytes) -> None:
        if isinstance(data, str):
            await self.native.send_text(data)
        else:
            await self.native.send_bytes(data)

    async def _close(self, code: int, reason: str) -> None:
        # robyn cannot send a close code or reason
        await self.native.close()


def _decoded(query) -> list[tuple[str, str]]:
    # Robyn passes query keys and values through without percent-decoding them; most have nothing to decode
    return [(unquote_plus(k) if "%" in k or "+" in k else k, unquote_plus(v) if "%" in v or "+" in v else v) for k, v in query.multi_items()]


def _url(scheme: str, host: str, path: str, query: list[tuple[str, str]]) -> str:
    return f"{scheme or 'http'}://{host}{path}" + (f"?{urlencode(query)}" if query else "")


def _form(request) -> FormData | None:
    """Robyn parses multipart bodies itself and discards the raw body. Files are keyed by filename and have no content type."""
    if not (request.headers.get("content-type") or "").startswith("multipart/form-data"):
        return None
    items: list[tuple[str, str | UploadFile]] = list(request.form_data.items())
    for filename, data in request.files.items():
        upload = UploadFile(filename)
        upload.file.write(data)
        upload.file.seek(0)
        upload.size = len(data)
        items.append((filename, upload))
    return FormData(items)


class RobynRequest(Request):
    """Reads the url, headers, query, client and form from Robyn's request when first used."""

    def __init__(self, native: NativeRequest):
        self.native = native
        self.method = native.method
        self.path_params = dict(native.path_params)
        self.state = {}
        body = native.body
        self._body = body.encode() if isinstance(body, str) else bytes(body)

    def _read_url(self) -> str:
        url = self.native.url
        return _url(url.scheme, url.host, url.path, _decoded(self.native.query_params))

    def _read_headers(self):
        return self.native.headers.multi_items()

    def _read_query(self) -> QueryParams:
        return QueryParams(_decoded(self.native.query_params))

    def _read_client(self) -> Address | None:
        return Address(self.native.ip_addr) if self.native.ip_addr else None

    async def form(self) -> FormData:
        if self._form is None:
            self._form = _form(self.native)
        return await super().form()


def _headers(pairs: list[tuple[str, str]]) -> Headers:
    out = Headers({})
    for k, v in pairs:
        out.append(k, v)
    return out


def _http(endpoint: HTTPEndpoint):
    # annotated, so Robyn passes the request without inspecting the parameter on every call
    async def handler(request: NativeRequest):
        response = await endpoint(RobynRequest(request))
        if isinstance(response, FileResponse):
            response = await response._in_memory()
        pairs = response.headers.multi_items()
        if isinstance(response, StreamingResponse):
            media_type = response.headers.get("content-type", "application/octet-stream")
            return NativeStreamingResponse(response.body_iterator(), response.status, _headers(pairs), media_type=media_type)
        # a dict is quicker to hand to Robyn's Response, but holds one value per name
        headers = dict(pairs)
        return NativeResponse(response.status, headers if len(headers) == len(pairs) else _headers(pairs), description=response.body)

    return handler


def _websocket(route: CompiledWebSocket):
    async def handler(websocket):
        url = _url("ws", "", route.pattern.template, _decoded(websocket.query_params))
        await route.dispatch(RobynWebSocket(url, native=websocket))

    return handler


def merge_openapi(app: Robyn, routes: list[CompiledRoute]) -> bool:
    """Add the routes to Robyn's own OpenAPI document, unless the app disabled it."""
    if app.openapi is None:
        return False
    from ..openapi import build_paths, merge_schema

    merge_schema(app.openapi.openapi_spec, build_paths(routes))
    return True


def apply(app: Robyn, routes: list[CompiledRoute], sockets: list[CompiledWebSocket]) -> None:
    for route in routes:
        methods = route.methods + (("HEAD",) if "GET" in route.methods and "HEAD" not in route.methods else ())
        for method in methods:
            app.add_route(method, route.pattern.render("robyn"), _http(route.endpoint(method)), include_in_schema=False)
    for socket in sockets:
        if socket.pattern.params:
            raise ValueError(f"Robyn websocket routes cannot have path parameters: {socket.pattern.template}")
        app.websocket(socket.pattern.template)(_websocket(socket))
