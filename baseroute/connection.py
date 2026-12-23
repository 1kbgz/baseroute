from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from .datastructures import URL, Address, Headers, QueryParams, parse_cookies

__all__ = ("Connection", "Identity")

_UNREAD: Any = object()


@dataclass(frozen=True)
class Identity:
    """Who made a request, as established by an authentication middleware."""

    subject: str | None = None
    scopes: frozenset[str] = frozenset()
    claims: Mapping[str, Any] = field(default_factory=dict)
    scheme: str = ""


class Connection:
    """What HTTP requests and websockets have in common.

    Backends subclass this to read the url, headers, query and client from the framework's own request on
    first access, by overriding the `_read_*` methods and setting only what every request needs.
    """

    _url: URL | None = None
    _headers: Headers | None = None
    _query: QueryParams | None = None
    _cookies: dict[str, str] | None = None
    _client: Address | None = _UNREAD
    _root_path: str | None = None
    identity: Identity | None = None
    # set when the handler asks for BackgroundTasks
    _background_tasks: Any = None
    _session: dict[str, Any] | None = None

    def __init__(
        self,
        url: str,
        *,
        path_params: Mapping[str, Any] | None = None,
        headers: Iterable[tuple[str, str]] | Mapping[str, str] = (),
        client: Address | tuple[str, int | None] | None = None,
        root_path: str = "",
        native: Any = None,
    ):
        self._url = URL(url)
        self.path_params: dict[str, Any] = dict(path_params or {})
        self._raw_headers = headers
        self._client = Address(*client) if client else None
        self._root_path = root_path.rstrip("/")
        self.native = native
        self.state: dict[str, Any] = {}

    def _read_url(self) -> str:
        raise NotImplementedError

    def _read_headers(self) -> Iterable[tuple[str, str]] | Mapping[str, str]:
        return self._raw_headers

    def _read_query(self) -> QueryParams:
        return QueryParams(self.url.query)

    def _read_client(self) -> Address | None:
        raise NotImplementedError

    def _read_root_path(self) -> str:
        return ""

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
    def url(self) -> URL:
        if self._url is None:
            self._url = URL(self._read_url())
        return self._url

    @url.setter
    def url(self, value: str) -> None:
        self._url = URL(value)

    @property
    def root_path(self) -> str:
        """The path the app is mounted at, such as a proxy's prefix: ASGI `root_path` or WSGI `SCRIPT_NAME`. `url` includes it."""
        if self._root_path is None:
            self._root_path = self._read_root_path().rstrip("/")
        return self._root_path

    @property
    def client(self) -> Address | None:
        if self._client is _UNREAD:
            self._client = self._read_client()
        return self._client

    @client.setter
    def client(self, value: Address | None) -> None:
        self._client = value

    @property
    def headers(self) -> Headers:
        if self._headers is None:
            self._headers = Headers(self._read_headers())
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
            # a backend's own parsed query stands in for parsing the url, until the url is read or replaced
            self._query = self._read_query() if self._url is None else QueryParams(self._url.query)
        return self._query

    @property
    def cookies(self) -> dict[str, str]:
        if self._cookies is None:
            self._cookies = {}
            for header in self.headers.getall("cookie"):
                self._cookies.update(parse_cookies(header))
        return self._cookies
