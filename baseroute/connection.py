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
        self._raw_headers = headers
        self._headers: Headers | None = None
        self._query: QueryParams | None = None
        self._cookies: dict[str, str] | None = None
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
    def headers(self) -> Headers:
        if self._headers is None:
            self._headers = Headers(self._raw_headers)
        return self._headers

    @headers.setter
    def headers(self, value: Headers) -> None:
        self._headers = value

    @property
    def path(self) -> str:
        return self.url.path

    @property
    def query(self) -> QueryParams:
        if self._query is None:
            self._query = QueryParams(self.url.query)
        return self._query

    @property
    def cookies(self) -> dict[str, str]:
        if self._cookies is None:
            self._cookies = {}
            for header in self.headers.getall("cookie"):
                self._cookies.update(parse_cookies(header))
        return self._cookies
