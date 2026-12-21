import json
from collections.abc import AsyncIterator, Iterable, Mapping
from typing import Any

from .datastructures import URL, Address, Headers, QueryParams, parse_cookies
from .exceptions import WebSocketDisconnect
from .status import WebSocketClose

__all__ = ("WebSocket",)


class WebSocket:
    """A framework-neutral websocket. Backends subclass this and implement the four `_` hooks.

    baseroute accepts the connection before calling your handler and closes it after the handler returns.
    """

    def __init__(
        self,
        url: str,
        *,
        path_params: Mapping[str, Any] | None = None,
        headers: Iterable[tuple[str, str]] | Mapping[str, str] = (),
        client: Address | tuple[str, int | None] | None = None,
        native: Any = None,
    ):
        self.url = URL(url)
        self.path_params: dict[str, Any] = dict(path_params or {})
        self.headers = Headers(headers)
        self.client = Address(*client) if client else None
        self.native = native
        self.state: dict[str, Any] = {}
        self.closed = False

    @property
    def path(self) -> str:
        return self.url.path

    @property
    def query(self) -> QueryParams:
        return QueryParams(self.url.query)

    @property
    def cookies(self) -> dict[str, str]:
        cookies: dict[str, str] = {}
        for header in self.headers.getall("cookie"):
            cookies.update(parse_cookies(header))
        return cookies

    async def _accept(self) -> None:
        raise NotImplementedError

    async def _receive(self) -> str | bytes:
        """Return the next message, or raise WebSocketDisconnect."""
        raise NotImplementedError

    async def _send(self, data: str | bytes) -> None:
        raise NotImplementedError

    async def _close(self, code: int, reason: str) -> None:
        raise NotImplementedError

    async def receive(self) -> str | bytes:
        try:
            return await self._receive()
        except WebSocketDisconnect:
            self.closed = True
            raise

    async def receive_text(self) -> str:
        data = await self.receive()
        return data if isinstance(data, str) else data.decode()

    async def receive_bytes(self) -> bytes:
        data = await self.receive()
        return data if isinstance(data, bytes) else data.encode()

    async def receive_json(self) -> Any:
        return json.loads(await self.receive())

    async def send(self, data: str | bytes) -> None:
        await self._send(data)

    async def send_text(self, data: str) -> None:
        await self._send(data)

    async def send_bytes(self, data: bytes) -> None:
        await self._send(bytes(data))

    async def send_json(self, data: Any) -> None:
        await self._send(json.dumps(data, separators=(",", ":"), ensure_ascii=False))

    async def close(self, code: int = WebSocketClose.NORMAL, reason: str = "") -> None:
        if not self.closed:
            self.closed = True
            await self._close(int(code), reason)

    async def __aiter__(self) -> AsyncIterator[str | bytes]:
        while True:
            try:
                yield await self.receive()
            except WebSocketDisconnect:
                return

    def __repr__(self) -> str:
        return f"WebSocket({self.url.path})"
