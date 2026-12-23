import json
from collections.abc import AsyncIterable, AsyncIterator, Iterable, Mapping
from typing import Any

from .connection import Connection
from .datastructures import Address, FormData
from .exceptions import PayloadTooLarge
from .forms import parse_form

__all__ = ("Request",)


class Request(Connection):
    """A framework-neutral HTTP request.

    The body is read lazily: from `stream` (an async iterable of chunks) if given, else from `body`.
    Backends that parse forms themselves pass the result as `form`.
    """

    _body: bytes | None = None
    _stream: AsyncIterable[bytes] | None = None
    _form: FormData | None = None
    max_body_size: int | None = None
    """The most bytes of body to read before raising PayloadTooLarge, or None for no limit. Set by `MaxBodySize`."""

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
        root_path: str = "",
        native: Any = None,
    ):
        super().__init__(url, path_params=path_params, headers=headers, client=client, root_path=root_path, native=native)
        self.method = method.upper()
        self._body: bytes | None = None if stream is not None else body
        self._stream = stream
        self._form = form

    async def stream(self) -> AsyncIterator[bytes]:
        """Yield the body in chunks as they arrive. The body can be streamed once unless `body()` already read it.

        With `max_body_size` set, raises PayloadTooLarge before reading when the content-length is over it, and as soon
        as more bytes than that have arrived.
        """
        limit = self.max_body_size
        if self._body is not None:
            if limit is not None:
                self._check_size(len(self._body), limit)
            if self._body:
                yield self._body
            return
        if self._stream is None:
            raise RuntimeError("request body has already been streamed")
        if limit is not None:
            self._check_length(limit)
        stream, self._stream = self._stream, None
        seen = 0
        async for chunk in stream:
            if chunk:
                if limit is not None:
                    seen += len(chunk)
                    self._check_size(seen, limit)
                yield bytes(chunk)

    @staticmethod
    def _check_size(size: int, limit: int) -> None:
        if size > limit:
            raise PayloadTooLarge(f"request body is larger than {limit} bytes")

    def _check_length(self, limit: int) -> None:
        length = self.headers.get("content-length", "")
        if length.isdigit():
            self._check_size(int(length), limit)

    async def body(self) -> bytes:
        if self._body is None:
            self._body = b"".join([chunk async for chunk in self.stream()])
        elif self.max_body_size is not None:
            self._check_size(len(self._body), self.max_body_size)
        return self._body

    async def text(self) -> str:
        return (await self.body()).decode()

    async def json(self) -> Any:
        return json.loads(await self.body() or b"null")

    async def form(self, *, max_files: int = 1000, max_fields: int = 1000, max_part_size: int = 1024 * 1024) -> FormData:
        """Parse an urlencoded or multipart body. Raises UnsupportedMediaType for other content types.

        Raises BadRequest as soon as the body has more than `max_files` files or `max_fields` other fields, or a field
        larger than `max_part_size` bytes. The form is parsed once: later calls return it whatever limits they pass.
        """
        if self._form is not None and self.max_body_size is not None:
            # a form the framework parsed itself, from a body it already read
            self._check_length(self.max_body_size)
            self._check_size(len(self._body or b""), self.max_body_size)
        if self._form is None:
            self._form = await parse_form(
                self.headers.get("content-type", ""), self.stream(), max_files=max_files, max_fields=max_fields, max_part_size=max_part_size
            )
        return self._form

    def __repr__(self) -> str:
        return f"Request({self.method} {self.url.path})"
