from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from .datastructures import URL, Address, Headers, QueryParams, parse_cookies

__all__ = ("Connection", "Identity")


@dataclass(frozen=True)
class Identity:
    """Who made a request, as established by an authentication middleware."""

    subject: str | None = None
    scopes: frozenset[str] = frozenset()
    claims: Mapping[str, Any] = field(default_factory=dict)
    scheme: str = ""


class Connection:
    """What HTTP requests and websockets have in common."""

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
        self.identity: Identity | None = None
        self._session: dict[str, Any] | None = None

    @property
    def session(self) -> dict[str, Any]:
        """The session data loaded by `Sessions` middleware. Raises `RuntimeError` without that middleware."""
        if self._session is None:
            raise RuntimeError("add Sessions middleware to use request.session")
        return self._session

    @session.setter
    def session(self, value: dict[str, Any]) -> None:
        self._session = value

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
