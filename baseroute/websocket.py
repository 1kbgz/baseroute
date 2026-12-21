import json
from collections.abc import AsyncIterator, Iterable, Mapping
from typing import Any

from .messages import Headers, QueryParams

__all__ = ("WebSocket", "WebSocketDisconnect")


class WebSocketDisconnect(Exception):
    def __init__(self, code: int = 1000):
        self.code = code
        super().__init__(code)


class WebSocket:
    """A framework-neutral websocket. Backends subclass this and implement the four `_` hooks.

    baseroute accepts the connection before calling your handler and closes it after the handler returns.
    """

    def __init__(
        self,
        path: str,
        *,
        path_params: Mapping[str, Any] | None = None,
        query: Iterable[tuple[str, str]] | Mapping[str, str] = (),
        headers: Iterable[tuple[str, str]] | Mapping[str, str] = (),
        native: Any = None,
    ):
        self.path = path
        self.path_params: dict[str, Any] = dict(path_params or {})
        self.query = QueryParams(query)
        self.headers = Headers(headers)
        self.native = native
        self.state: dict[str, Any] = {}
        self.closed = False

    async def _accept(self) -> None:
        raise NotImplementedError

    async def _receive(self) -> str | bytes:
        """Return the next message, or raise WebSocketDisconnect."""
        raise NotImplementedError

    async def _send(self, data: str | bytes) -> None:
        raise NotImplementedError

    async def _close(self, code: int) -> None:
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
        await self._send(json.dumps(data, separators=(",", ":")))

    async def close(self, code: int = 1000) -> None:
        if not self.closed:
            self.closed = True
            await self._close(code)

    async def __aiter__(self) -> AsyncIterator[str | bytes]:
        while True:
            try:
                yield await self.receive()
            except WebSocketDisconnect:
                return

    def __repr__(self) -> str:
        return f"WebSocket({self.path})"
