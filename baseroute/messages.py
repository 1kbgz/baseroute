import json
from collections.abc import Iterable, Iterator, Mapping
from http import HTTPStatus
from typing import Any

__all__ = (
    "HTMLResponse",
    "HTTPException",
    "Headers",
    "JSONResponse",
    "QueryParams",
    "Request",
    "Response",
    "to_response",
)


class QueryParams(Mapping[str, str]):
    """Ordered multi-value mapping. Item access returns the first value for a key."""

    def __init__(self, items: Iterable[tuple[str, str]] | Mapping[str, str] = ()):
        pairs = items.items() if isinstance(items, Mapping) else items
        self._items: list[tuple[str, str]] = [(str(k), str(v)) for k, v in pairs]

    def _key(self, key: str) -> str:
        return key

    def __getitem__(self, key: str) -> str:
        key = self._key(key)
        for k, v in self._items:
            if self._key(k) == key:
                return v
        raise KeyError(key)

    def __iter__(self) -> Iterator[str]:
        seen = set()
        for k, _ in self._items:
            if self._key(k) not in seen:
                seen.add(self._key(k))
                yield k

    def __len__(self) -> int:
        return len({self._key(k) for k, _ in self._items})

    def getall(self, key: str) -> list[str]:
        key = self._key(key)
        return [v for k, v in self._items if self._key(k) == key]

    def multi_items(self) -> list[tuple[str, str]]:
        return list(self._items)

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self._items!r})"


class Headers(QueryParams):
    """Case-insensitive multi-value mapping. Assignment replaces every value for a key; `add` appends."""

    def _key(self, key: str) -> str:
        return key.lower()

    def __setitem__(self, key: str, value: str) -> None:
        del self[key]
        self._items.append((key, str(value)))

    def __delitem__(self, key: str) -> None:
        key = self._key(key)
        self._items = [(k, v) for k, v in self._items if self._key(k) != key]

    def add(self, key: str, value: str) -> None:
        self._items.append((key, str(value)))


class Request:
    """A framework-neutral HTTP request. The body is read before handlers run."""

    def __init__(
        self,
        method: str,
        path: str,
        *,
        path_params: Mapping[str, Any] | None = None,
        query: Iterable[tuple[str, str]] | Mapping[str, str] = (),
        headers: Iterable[tuple[str, str]] | Mapping[str, str] = (),
        body: bytes = b"",
        native: Any = None,
    ):
        self.method = method.upper()
        self.path = path
        self.path_params: dict[str, Any] = dict(path_params or {})
        self.query = QueryParams(query)
        self.headers = Headers(headers)
        self.body = body
        self.native = native
        self.state: dict[str, Any] = {}

    @property
    def text(self) -> str:
        return self.body.decode()

    def json(self) -> Any:
        return json.loads(self.body or b"null")

    def __repr__(self) -> str:
        return f"Request({self.method} {self.path})"


class Response:
    def __init__(
        self,
        content: str | bytes = b"",
        status: int = 200,
        headers: Mapping[str, str] | Iterable[tuple[str, str]] | None = None,
        media_type: str | None = None,
    ):
        self.status = status
        self.body = content.encode() if isinstance(content, str) else bytes(content)
        self.headers = Headers(headers or ())
        if media_type is None and isinstance(content, str) and content:
            media_type = "text/plain; charset=utf-8"
        if media_type is not None and "content-type" not in self.headers:
            self.headers["content-type"] = media_type

    @property
    def text(self) -> str:
        return self.body.decode()

    def __repr__(self) -> str:
        return f"Response({self.status}, {len(self.body)} bytes)"


class JSONResponse(Response):
    def __init__(self, content: Any, status: int = 200, headers: Mapping[str, str] | Iterable[tuple[str, str]] | None = None):
        super().__init__(json.dumps(content, separators=(",", ":")).encode(), status, headers, "application/json")


class HTMLResponse(Response):
    def __init__(self, content: str, status: int = 200, headers: Mapping[str, str] | Iterable[tuple[str, str]] | None = None):
        super().__init__(content, status, headers, "text/html; charset=utf-8")


class HTTPException(Exception):
    """Raise from a handler or middleware to short-circuit with an error response."""

    def __init__(self, status: int, detail: Any = None, headers: Mapping[str, str] | None = None):
        self.status = status
        self.detail = HTTPStatus(status).phrase if detail is None else detail
        self.headers = dict(headers or {})
        super().__init__(status, self.detail)

    def to_response(self) -> Response:
        if isinstance(self.detail, str):
            return Response(self.detail, self.status, self.headers)
        return JSONResponse(self.detail, self.status, self.headers)


def to_response(result: Any) -> Response:
    """Coerce a handler return value: Response, None (204), dict/list (JSON), str (text), bytes, or (body, status[, headers])."""
    if isinstance(result, Response):
        return result
    if isinstance(result, tuple) and 2 <= len(result) <= 3:
        response = to_response(result[0])
        response.status = result[1]
        for k, v in (result[2] if len(result) == 3 else {}).items():
            response.headers[k] = v
        return response
    if result is None:
        return Response(status=204)
    if isinstance(result, (bytes, bytearray, memoryview)):
        return Response(bytes(result), media_type="application/octet-stream")
    if isinstance(result, str):
        return Response(result, media_type="text/plain; charset=utf-8")
    return JSONResponse(result)
