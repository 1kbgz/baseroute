"""Sessions stored in a signed cookie."""

import base64
import hashlib
import hmac
import json
import time
from typing import Any, Literal

from .connection import Connection
from .middleware import Middleware

__all__ = ("Sessions",)


def _b64encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _b64decode(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


class Sessions(Middleware):
    """Keep a JSON-serializable dict per client in a signed cookie, available as `request.session` and `ws.session`.

    The cookie is signed with HMAC-SHA256, so clients can read the session but not change it. It is written only when
    the session changes, and expires `max_age` seconds after the last write. Websockets can read the session but not
    change the cookie.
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
    ):
        secret = secret.encode() if isinstance(secret, str) else secret
        self._key = hashlib.sha256(b"baseroute.sessions:" + secret).digest()
        self.cookie = cookie
        self.max_age = max_age
        self.path = path
        self.domain = domain
        self.secure = secure
        self.samesite = samesite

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

    def _load(self, conn: Connection) -> str:
        conn.session = self.loads(conn.cookies.get(self.cookie))
        return json.dumps(conn.session, sort_keys=True)

    async def http(self, request, call_next):
        before = self._load(request)
        response = await call_next(request)
        if json.dumps(request.session, sort_keys=True) != before:
            if request.session:
                response.set_cookie(
                    self.cookie,
                    self.dumps(request.session),
                    max_age=self.max_age,
                    path=self.path,
                    domain=self.domain,
                    secure=self.secure,
                    httponly=True,
                    samesite=self.samesite,
                )
            else:
                response.delete_cookie(self.cookie, path=self.path, domain=self.domain)
        return response

    async def websocket(self, ws, call_next):
        self._load(ws)
        await call_next(ws)
