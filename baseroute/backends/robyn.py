from urllib.parse import unquote_plus, urlencode

from robyn import Headers, Response as NativeResponse, Robyn, StreamingResponse as NativeStreamingResponse
from robyn.ws import WebSocketDisconnect as NativeDisconnect

from ..datastructures import FormData, UploadFile
from ..exceptions import WebSocketDisconnect
from ..requests import Request
from ..responses import FileResponse, StreamingResponse
from ..router import CompiledRoute, CompiledWebSocket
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


def _url(scheme: str, host: str, path: str, query: list[tuple[str, str]]) -> str:
    # Robyn passes query keys and values through without percent-decoding them
    decoded = [(unquote_plus(k), unquote_plus(v)) for k, v in query]
    return f"{scheme or 'http'}://{host}{path}" + (f"?{urlencode(decoded)}" if decoded else "")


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


def _http(route: CompiledRoute):
    async def handler(request):
        body = request.body
        headers = request.headers.multi_items()
        url = request.url
        native_request = Request(
            request.method,
            _url(url.scheme, url.host, url.path, request.query_params.multi_items()),
            path_params=request.path_params,
            headers=headers,
            client=(request.ip_addr, None) if request.ip_addr else None,
            body=body.encode() if isinstance(body, str) else bytes(body),
            form=_form(request),
            native=request,
        )
        response = await route.dispatch(native_request)
        if isinstance(response, FileResponse):
            response = await response._in_memory()
        out = Headers({})
        for k, v in response.headers.multi_items():
            out.append(k, v)
        if isinstance(response, StreamingResponse):
            media_type = response.headers.get("content-type", "application/octet-stream")
            return NativeStreamingResponse(response.body_iterator(), response.status, out, media_type=media_type)
        return NativeResponse(response.status, out, description=response.body)

    return handler


def _websocket(route: CompiledWebSocket):
    async def handler(websocket):
        url = _url("ws", "", route.pattern.template, websocket.query_params.multi_items())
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
            app.add_route(method, route.pattern.render("robyn"), _http(route), include_in_schema=False)
    for socket in sockets:
        if socket.pattern.params:
            raise ValueError(f"Robyn websocket routes cannot have path parameters: {socket.pattern.template}")
        app.websocket(socket.pattern.template)(_websocket(socket))
