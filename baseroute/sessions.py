"""Sessions stored in a signed cookie, or in a store with a signed session id in the cookie."""

import base64
import hashlib
import hmac
import json
import secrets
import time
from typing import Any, Literal, Protocol

from .connection import Connection
from .middleware import Middleware

__all__ = ("MemorySessionStore", "SessionStore", "Sessions")


class SessionStore(Protocol):
    """Where `Sessions(store=...)` keeps session data, by session id."""

    async def load(self, session_id: str) -> dict[str, Any] | None:
        """The session stored under `session_id`, or None if there is none or it expired."""
        ...

    async def save(self, session_id: str, data: dict[str, Any], max_age: int | None) -> None:
        """Store `data` under `session_id`, to expire `max_age` seconds from now, or never with None."""
        ...

    async def delete(self, session_id: str) -> None:
        """Remove the session stored under `session_id`, if any."""
        ...


class MemorySessionStore:
    """A `SessionStore` in this process's memory. Each server process has its own, and sessions end when it exits.

    Sessions are stored as JSON, so what `load` returns is a copy. Expired sessions are removed when found, and
    all of them once the store holds `max_sessions` entries.
    """

    def __init__(self, max_sessions: int = 100_000):
        self.max_sessions = max_sessions
        self._sessions: dict[str, tuple[float | None, str]] = {}

    async def load(self, session_id: str) -> dict[str, Any] | None:
        entry = self._sessions.get(session_id)
        if entry is None:
            return None
        expires_at, data = entry
        if expires_at is not None and expires_at < time.time():
            del self._sessions[session_id]
            return None
        return json.loads(data)

    async def save(self, session_id: str, data: dict[str, Any], max_age: int | None) -> None:
        if len(self._sessions) >= self.max_sessions and session_id not in self._sessions:
            now = time.time()
            self._sessions = {k: v for k, v in self._sessions.items() if v[0] is None or v[0] >= now}
        self._sessions[session_id] = (time.time() + max_age if max_age is not None else None, json.dumps(data, separators=(",", ":")))

    async def delete(self, session_id: str) -> None:
        self._sessions.pop(session_id, None)


def _b64encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _b64decode(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


class Sessions(Middleware):
    """Keep a JSON-serializable dict per client, available as `request.session` and `ws.session`.

    Without `store`, the session is in a cookie signed with HMAC-SHA256, so clients can read the session but not change
    it. With a `store`, the cookie holds only a random session id, signed the same way, and the data is in the store.
    The cookie is written only when the session changes, and expires `max_age` seconds after the last write. Websockets
    can read the session but not change it.
    """

    def __init__(
        self,
        secret: str | bytes,
        *,
        cookie: str = "session",
        max_age: int | None = 14 * 24 * 3600,
        path: str = "/",
        domain: str | None = None,
        secure: bool = False,
        samesite: Literal["lax", "strict", "none"] = "lax",
        store: SessionStore | None = None,
    ):
        secret = secret.encode() if isinstance(secret, str) else secret
        self._key = hashlib.sha256(b"baseroute.sessions:" + secret).digest()
        self.cookie = cookie
        self.max_age = max_age
        self.path = path
        self.domain = domain
        self.secure = secure
        self.samesite = samesite
        self.store = store

    def _signature(self, payload: str) -> str:
        return _b64encode(hmac.new(self._key, payload.encode(), hashlib.sha256).digest())

    def dumps(self, session: dict[str, Any]) -> str:
        """The signed cookie value for `session`."""
        payload = f"{_b64encode(json.dumps(session, separators=(',', ':')).encode())}.{int(time.time())}"
        return f"{payload}.{self._signature(payload)}"

    def loads(self, value: str | None) -> dict[str, Any]:
        """The session in a cookie value, or an empty session if the value is missing, tampered with, or expired."""
        if not value or value.count(".") != 2:
            return {}
        payload, signature = value.rsplit(".", 1)
        if not hmac.compare_digest(signature, self._signature(payload)):
            return {}
        data, issued = payload.split(".")
        if self.max_age is not None and int(issued) + self.max_age < time.time():
            return {}
        try:
            session = json.loads(_b64decode(data))
        except ValueError:
            return {}
        return session if isinstance(session, dict) else {}

    def _session_id(self, value: str | None) -> str | None:
        if not value:
            return None
        session_id, _, signature = value.rpartition(".")
        return session_id if session_id and hmac.compare_digest(signature, self._signature(session_id)) else None

    async def _load(self, conn: Connection) -> tuple[str, str | None]:
        value = conn.cookies.get(self.cookie)
        if self.store is None:
            conn.session, session_id = self.loads(value), None
        else:
            session_id = self._session_id(value)
            stored = await self.store.load(session_id) if session_id is not None else None
            conn.session = stored if isinstance(stored, dict) else {}
            if stored is None:
                session_id = None
        return json.dumps(conn.session, sort_keys=True), session_id

    async def _save(self, session: dict[str, Any], session_id: str | None) -> str:
        if self.store is None:
            return self.dumps(session)
        if session_id is None:
            session_id = secrets.token_urlsafe(32)
        await self.store.save(session_id, session, self.max_age)
        return f"{session_id}.{self._signature(session_id)}"

    async def http(self, request, call_next):
        before, session_id = await self._load(request)
        response = await call_next(request)
        if json.dumps(request.session, sort_keys=True) != before:
            if request.session:
                response.set_cookie(
                    self.cookie,
                    await self._save(request.session, session_id),
                    max_age=self.max_age,
                    path=self.path,
                    domain=self.domain,
                    secure=self.secure,
                    httponly=True,
                    samesite=self.samesite,
                )
            else:
                if self.store is not None and session_id is not None:
                    await self.store.delete(session_id)
                response.delete_cookie(self.cookie, path=self.path, domain=self.domain)
        return response

    async def websocket(self, ws, call_next):
        await self._load(ws)
        await call_next(ws)
