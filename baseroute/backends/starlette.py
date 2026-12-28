from contextlib import asynccontextmanager

from starlette.requests import Request as NativeRequest
from starlette.responses import Response as NativeResponse, StreamingResponse as NativeStreamingResponse
from starlette.routing import Mount, Route, WebSocketRoute
from starlette.types import ASGIApp
from starlette.websockets import WebSocket as NativeWebSocket, WebSocketDisconnect as NativeDisconnect, WebSocketState

from ..datastructures import Address, QueryParams
from ..exceptions import WebSocketDisconnect
from ..requests import Request
from ..responses import FileResponse, Response, StreamingResponse, dumps
from ..router import CompiledMount, CompiledRoute, CompiledWebSocket
from ..websocket import WebSocket
from ._asgi import PATHSEND, mounted, pathsend, then


class StarletteWebSocket(WebSocket):
    async def _accept(self) -> None:
        await self.native.accept()

    async def _receive(self) -> str | bytes:
        message = await self.native.receive()
        if message["type"] == "websocket.disconnect":
            raise WebSocketDisconnect(message.get("code", 1000), message.get("reason") or "")
        return message["text"] if message.get("text") is not None else message["bytes"]

    async def _send(self, data: str | bytes) -> None:
        try:
            if isinstance(data, str):
                await self.native.send_text(data)
            else:
                await self.native.send_bytes(data)
        except NativeDisconnect as e:
            raise WebSocketDisconnect(e.code, e.reason) from None

    async def _close(self, code: int, reason: str) -> None:
        # a handler given `native` may have closed it, or seen the client leave, already
        if WebSocketState.DISCONNECTED not in (self.native.client_state, self.native.application_state):
            await self.native.close(code, reason or None)


class StarletteRequest(Request):
    """Reads the url, headers, query and client from starlette's request when first used."""

    def __init__(self, native: NativeRequest):
        self.native = native
        self.method = native.method
        self.path_params = dict(native.path_params)
        self.state = {}
        self._stream = native.stream()

    def _read_url(self) -> str:
        return str(self.native.url)

    def _read_headers(self):
        return self.native.headers.items()

    def _read_query(self) -> QueryParams:
        return QueryParams(self.native.scope.get("query_string", b"").decode())

    def _read_client(self) -> Address | None:
        client = self.native.client
        return Address(*client) if client else None

    def _read_root_path(self) -> str:
        return self.native.scope.get("root_path", "")


async def _respond(response: Response, native: NativeRequest) -> ASGIApp:
    out = await _native(response, native)
    return out if response.background is None else then(out, response.background)


async def _native(response: Response, native: NativeRequest) -> ASGIApp:
    if isinstance(response, FileResponse):
        if PATHSEND in native.scope.get("extensions", {}):
            return pathsend(response)
        response = await response._in_memory()
    if isinstance(response, StreamingResponse):
        out = NativeStreamingResponse(response.body_iterator(), response.status)
    else:
        out = NativeResponse(response.body, response.status)
    # what out.headers.append does, without building starlette's header view
    out.raw_headers += [(k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in response.headers.multi_items()]
    return out


def _json(data: dict | list, native: NativeRequest) -> NativeResponse:
    return NativeResponse(dumps(data), media_type="application/json")


def _http(route: CompiledRoute):
    endpoints = route.direct(StarletteRequest, _respond, _json)
    if len(route.methods) == 1:
        # starlette sends HEAD to a GET route's endpoint, which serves both
        return endpoints[route.methods[0]]

    async def endpoint(native: NativeRequest) -> ASGIApp:
        # starlette answers methods the route does not have itself
        return await endpoints[native.method](native)

    return endpoint


def _websocket(route: CompiledWebSocket):
    async def endpoint(native: NativeWebSocket) -> None:
        ws = StarletteWebSocket(
            str(native.url),
            path_params=native.path_params,
            headers=native.headers.items(),
            client=native.client,
            root_path=native.scope.get("root_path", ""),
            native=native,
        )
        await route.dispatch(ws)

    return endpoint


def merge_openapi(app, routes: list[CompiledRoute]) -> bool:
    """Add the routes to FastAPI's own OpenAPI document. Plain Starlette has none."""
    if not any(cls.__module__.startswith("fastapi") for cls in type(app).__mro__):
        return False
    from ..openapi import build_paths, merge_schema

    original = app.openapi

    def openapi() -> dict:
        if not app.openapi_schema:
            merge_schema(original(), build_paths(routes))
        return app.openapi_schema

    app.openapi = openapi
    app.openapi_schema = None
    return True


def mount(app, mounts: list[CompiledMount]) -> None:
    for m in mounts:
        app.router.routes.append(Mount(m.path, app=mounted(m)))


def apply(app, routes: list[CompiledRoute], sockets: list[CompiledWebSocket]) -> None:
    for route in routes:
        app.router.routes.append(Route(route.pattern.render("starlette"), _http(route), methods=list(route.methods), include_in_schema=False))
    for socket in sockets:
        app.router.routes.append(WebSocketRoute(socket.pattern.render("starlette"), _websocket(socket)))


def on_shutdown(app, hook) -> None:
    """Run `hook` before the cleanup in the app's own lifespan."""
    lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def wrapped(app):
        async with lifespan(app) as state:
            try:
                yield state
            finally:
                await hook()

    app.router.lifespan_context = wrapped
