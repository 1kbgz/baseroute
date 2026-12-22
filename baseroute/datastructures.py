import tempfile
from collections.abc import Iterable, Iterator, Mapping
from typing import IO, Any, NamedTuple
from urllib.parse import SplitResult, parse_qsl, urlsplit

from .baseroute import parse_query

__all__ = ("URL", "Address", "FormData", "Headers", "QueryParams", "UploadFile", "parse_cookies")

_MISSING = object()


class Address(NamedTuple):
    """A peer address. `port` is None when the framework does not report it."""

    host: str
    port: int | None = None


class URL(str):
    """A URL string with its parts exposed as properties."""

    @property
    def _parts(self) -> SplitResult:
        return urlsplit(self)

    @property
    def scheme(self) -> str:
        return self._parts.scheme

    @property
    def netloc(self) -> str:
        return self._parts.netloc

    @property
    def hostname(self) -> str | None:
        return self._parts.hostname

    @property
    def port(self) -> int | None:
        return self._parts.port

    @property
    def path(self) -> str:
        return self._parts.path or "/"

    @property
    def query(self) -> str:
        return self._parts.query

    @property
    def fragment(self) -> str:
        return self._parts.fragment

    def __repr__(self) -> str:
        return f"URL({str(self)!r})"


def from_latin1(text: str) -> str:
    """Decode as UTF-8 text from a server that passes raw bytes as latin-1 characters, as WSGI servers and Tornado do."""
    return text if text.isascii() else text.encode("latin-1").decode("utf-8", "replace")


class QueryParams(Mapping[str, Any]):
    """Ordered multi-value mapping. Item access returns the first value for a key; `getall` returns every value."""

    def __init__(self, items: "Iterable[tuple[str, Any]] | Mapping[str, Any] | str" = ()):
        if isinstance(items, str):
            try:
                # `parse_qsl(items, keep_blank_values=True)`, in Rust
                self._items: list[tuple[str, Any]] = parse_query(items)
            except UnicodeEncodeError:
                # a Rust string cannot hold the lone surrogates a server decodes invalid UTF-8 to
                self._items = parse_qsl(items, keep_blank_values=True)
        else:
            pairs = items.items() if isinstance(items, Mapping) else items
            self._items = [(str(k), self._value(v)) for k, v in pairs]

    def _value(self, value: Any) -> Any:
        return str(value)

    def _key(self, key: str) -> str:
        return key

    def __getitem__(self, key: str) -> Any:
        value = self.get(key, _MISSING)
        if value is _MISSING:
            raise KeyError(self._key(key))
        return value

    def get(self, key: object, default: Any = None) -> Any:
        if not isinstance(key, str):
            return default
        for k, v in self._items:
            if k == key:
                return v
        return default

    def __contains__(self, key: object) -> bool:
        return self.get(key, _MISSING) is not _MISSING

    def __iter__(self) -> Iterator[str]:
        seen = set()
        for k, _ in self._items:
            if self._key(k) not in seen:
                seen.add(self._key(k))
                yield k

    def __len__(self) -> int:
        return len({self._key(k) for k, _ in self._items})

    def getall(self, key: str) -> list[Any]:
        key = self._key(key)
        return [v for k, v in self._items if self._key(k) == key]

    def multi_items(self) -> list[tuple[str, Any]]:
        return list(self._items)

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self._items!r})"


class Headers(QueryParams):
    """Case-insensitive multi-value mapping. Assignment replaces every value for a key; `add` appends one."""

    def _key(self, key: str) -> str:
        return key.lower()

    def get(self, key: object, default: Any = None) -> Any:
        if not isinstance(key, str):
            return default
        key = key.lower()
        for k, v in self._items:
            if k.lower() == key:
                return v
        return default

    def __setitem__(self, key: str, value: str) -> None:
        del self[key]
        self._items.append((key, str(value)))

    def __delitem__(self, key: str) -> None:
        key = self._key(key)
        self._items = [(k, v) for k, v in self._items if self._key(k) != key]

    def add(self, key: str, value: str) -> None:
        self._items.append((key, str(value)))


class UploadFile:
    """A file from a multipart form. Contents are spooled to disk above 1 MiB."""

    def __init__(self, filename: str | None, *, content_type: str = "application/octet-stream", headers: Headers | None = None):
        self.filename = filename
        self.content_type = content_type
        self.headers = headers or Headers()
        self.file: IO[bytes] = tempfile.SpooledTemporaryFile(max_size=1024 * 1024)  # noqa: SIM115 closed by close()
        self.size = 0

    async def write(self, data: bytes) -> None:
        self.file.write(data)
        self.size += len(data)

    async def read(self, size: int = -1) -> bytes:
        return self.file.read(size)

    async def seek(self, offset: int) -> None:
        self.file.seek(offset)

    async def close(self) -> None:
        self.file.close()

    def __repr__(self) -> str:
        return f"UploadFile(filename={self.filename!r}, content_type={self.content_type!r}, size={self.size})"


class FormData(QueryParams):
    """Form fields. Values are `str` for plain fields and `UploadFile` for file fields."""

    def _value(self, value: Any) -> Any:
        return value if isinstance(value, UploadFile) else str(value)

    async def close(self) -> None:
        for _, value in self._items:
            if isinstance(value, UploadFile):
                await value.close()


def parse_cookies(header: str) -> dict[str, str]:
    """Parse a `Cookie` request header. Malformed pairs are skipped."""
    cookies = {}
    for chunk in header.split(";"):
        key, sep, value = chunk.partition("=")
        key, value = key.strip(), value.strip()
        if sep and key:
            cookies[key] = value[1:-1] if len(value) >= 2 and value[0] == value[-1] == '"' else value
    return cookies
