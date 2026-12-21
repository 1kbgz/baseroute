import json
from collections.abc import AsyncIterable, AsyncIterator, Iterable, Mapping
from typing import Any

from .datastructures import URL, Address, FormData, Headers, QueryParams, parse_cookies
from .forms import parse_form

__all__ = ("Request",)


class Request:
    """A framework-neutral HTTP request.

    The body is read lazily: from `stream` (an async iterable of chunks) if given, else from `body`.
    Backends that parse forms themselves pass the result as `form`.
    """

    def __init__(
        self,
        method: str,
        url: str,
        *,
        path_params: Mapping[str, Any] | None = None,
        headers: Iterable[tuple[str, str]] | Mapping[str, str] = (),
        client: Address | tuple[str, int | None] | None = None,
        body: bytes = b"",
        stream: AsyncIterable[bytes] | None = None,
        form: FormData | None = None,
        native: Any = None,
    ):
        self.method = method.upper()
        self.url = URL(url)
        self.path_params: dict[str, Any] = dict(path_params or {})
        self.headers = Headers(headers)
        self.client = Address(*client) if client else None
        self.native = native
        self.state: dict[str, Any] = {}
        self._body: bytes | None = None if stream is not None else body
        self._stream = stream
        self._form = form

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

    async def stream(self) -> AsyncIterator[bytes]:
        """Yield the body in chunks as they arrive. The body can be streamed once unless `body()` already read it."""
        if self._body is not None:
            if self._body:
                yield self._body
            return
        if self._stream is None:
            raise RuntimeError("request body has already been streamed")
        stream, self._stream = self._stream, None
        async for chunk in stream:
            if chunk:
                yield bytes(chunk)

    async def body(self) -> bytes:
        if self._body is None:
            self._body = b"".join([chunk async for chunk in self.stream()])
        return self._body

    async def text(self) -> str:
        return (await self.body()).decode()

    async def json(self) -> Any:
        return json.loads(await self.body() or b"null")

    async def form(self) -> FormData:
        """Parse an urlencoded or multipart body. Raises UnsupportedMediaType for other content types."""
        if self._form is None:
            self._form = await parse_form(self.headers.get("content-type", ""), self.stream())
        return self._form

    def __repr__(self) -> str:
        return f"Request({self.method} {self.url.path})"
