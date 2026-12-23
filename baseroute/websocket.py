import json
from collections.abc import AsyncIterator
from typing import Any

from .connection import Connection
from .exceptions import WebSocketDisconnect
from .status import WebSocketClose

__all__ = ("WebSocket",)


class WebSocket(Connection):
    """A framework-neutral websocket. Backends subclass this and implement the four `_` hooks.

    baseroute accepts the connection before calling your handler, unless the route was registered with `accept=False`,
    and closes it after the handler returns.
    """

    accepted = False
    closed = False

    async def _accept(self) -> None:
        raise NotImplementedError

    async def _receive(self) -> str | bytes:
        """Return the next message, or raise WebSocketDisconnect."""
        raise NotImplementedError

    async def _send(self, data: str | bytes) -> None:
        raise NotImplementedError

    async def _close(self, code: int, reason: str) -> None:
        raise NotImplementedError

    async def accept(self) -> None:
        """Accept the connection, on a route registered with `accept=False`. Does nothing once accepted."""
        if not self.accepted:
            self.accepted = True
            await self._accept()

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
        """Send a message. Raises WebSocketDisconnect once the connection is closed, or the client has gone."""
        if self.closed:
            raise WebSocketDisconnect()
        try:
            await self._send(data)
        except WebSocketDisconnect:
            self.closed = True
            raise

    async def send_text(self, data: str) -> None:
        await self.send(data)

    async def send_bytes(self, data: bytes) -> None:
        await self.send(bytes(data))

    async def send_json(self, data: Any) -> None:
        await self.send(json.dumps(data, separators=(",", ":"), ensure_ascii=False))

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
