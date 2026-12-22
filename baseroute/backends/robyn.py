from functools import cached_property
from typing import Any
from urllib.parse import unquote, unquote_plus, urlencode

from robyn import Headers, Request as NativeRequest, Response as NativeResponse, Robyn, StreamingResponse as NativeStreamingResponse
from robyn.ws import WebSocketDisconnect as NativeDisconnect

from ..baseroute import unquote_pairs
from ..datastructures import Address, FormData, QueryParams, UploadFile
from ..exceptions import WebSocketDisconnect
from ..requests import Request
from ..responses import FileResponse, Response, StreamingResponse
from ..router import CompiledRoute, CompiledWebSocket, HTTPEndpoint, RawEndpoint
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


def _decoded(query) -> QueryParams:
    # Robyn splits the query string but leaves keys and values percent-encoded
    params = QueryParams.__new__(QueryParams)
    params._items = unquote_pairs(query.multi_items())
    return params


class RobynQueryParams(QueryParams):
    """Robyn's parsed query, decoded when used. A lookup goes to Robyn's own parse, and the whole query is decoded only when needed."""

    def __init__(self, native):
        self.native = native

    @cached_property
    def _items(self) -> list[tuple[str, Any]]:
        return _decoded(self.native)._items

    def get(self, key: object, default: Any = None) -> Any:
        if isinstance(key, str):
            value = self.native.get_first(key)
            if value is not None:
                return unquote_plus(value) if "%" in value or "+" in value else value
        # a missing name may still be in the query with escapes in it
        return super().get(key, default)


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
        # a new dict on every access, with values still percent-encoded
        self.path_params = path_params = native.path_params
        for name, value in path_params.items():
            if "%" in value:
                path_params[name] = unquote(value)
        self.state = {}
        body = native.body
        self._body = body if type(body) is bytes else body.encode() if isinstance(body, str) else bytes(body)

    @cached_property
    def method(self) -> str:
        # read on first use: routes are registered per method, so most requests never need it
        return self.native.method

    def _read_url(self) -> str:
        url = self.native.url
        return _url(url.scheme, url.host, url.path, _decoded(self.native.query_params).multi_items())

    def _read_headers(self):
        return self.native.headers.multi_items()

    def _read_query(self) -> QueryParams:
        return RobynQueryParams(self.native.query_params)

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


def _native(response: Response) -> NativeResponse | NativeStreamingResponse:
    if isinstance(response, StreamingResponse):
        media_type = response.headers.get("content-type", "application/octet-stream")
        return NativeStreamingResponse(response.body_iterator(), response.status, _headers(response.headers.multi_items()), media_type=media_type)
    pairs = response.headers._items
    if len(pairs) == 1:
        # the common case, a content type alone
        ((name, value),) = pairs
        return NativeResponse(response.status, {name: value}, description=response.body)
    # a dict is quicker to hand to Robyn's Response, but holds one value per name
    headers = dict(pairs)
    return NativeResponse(response.status, headers if len(headers) == len(pairs) else _headers(pairs), description=response.body)


def _http(endpoint: HTTPEndpoint):
    # annotated, so Robyn passes the request without inspecting the parameter on every call
    async def handler(request: NativeRequest):
        response = await endpoint(RobynRequest(request))
        if isinstance(response, FileResponse):
            response = await response._in_memory()
        return _native(response)

    return handler


def _native_json(endpoint: RawEndpoint):
    async def handler(request: NativeRequest):
        result = await endpoint(RobynRequest(request))
        # Robyn encodes a dict or list itself, in Rust, as it does for its own handlers
        if isinstance(result, (dict, list)):
            return result
        if isinstance(result, FileResponse):
            result = await result._in_memory()
        return _native(result)

    return handler


def _websocket(route: CompiledWebSocket):
    async def handler(websocket):
        url = _url("ws", "", route.pattern.template, _decoded(websocket.query_params).multi_items())
        await route.dispatch(RobynWebSocket(url, native=websocket))

    return handler


def merge_openapi(app: Robyn, routes: list[CompiledRoute]) -> bool:
    """Add the routes to Robyn's own OpenAPI document, unless the app disabled it."""
    if app.openapi is None:
        return False
    from ..openapi import build_paths, merge_schema

    merge_schema(app.openapi.openapi_spec, build_paths(routes))
    return True


def apply(app: Robyn, routes: list[CompiledRoute], sockets: list[CompiledWebSocket], native_json: bool = False) -> None:
    for route in routes:
        methods = route.methods + (("HEAD",) if "GET" in route.methods and "HEAD" not in route.methods else ())
        for method in methods:
            handler = _native_json(route.raw_endpoint(method)) if native_json else _http(route.endpoint(method))
            app.add_route(method, route.pattern.render("robyn"), handler, include_in_schema=False)
    for socket in sockets:
        if socket.pattern.params:
            raise ValueError(f"Robyn websocket routes cannot have path parameters: {socket.pattern.template}")
        app.websocket(socket.pattern.template)(_websocket(socket))
