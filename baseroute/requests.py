import json
from collections.abc import AsyncIterable, AsyncIterator, Iterable, Mapping
from typing import Any

from .connection import Connection
from .datastructures import Address, FormData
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

    async def form(self, *, max_files: int = 1000, max_fields: int = 1000, max_part_size: int = 1024 * 1024) -> FormData:
        """Parse an urlencoded or multipart body. Raises UnsupportedMediaType for other content types.

        Raises BadRequest as soon as the body has more than `max_files` files or `max_fields` other fields, or a field
        larger than `max_part_size` bytes. The form is parsed once: later calls return it whatever limits they pass.
        """
        if self._form is None:
            self._form = await parse_form(
                self.headers.get("content-type", ""), self.stream(), max_files=max_files, max_fields=max_fields, max_part_size=max_part_size
            )
        return self._form

    def __repr__(self) -> str:
        return f"Request({self.method} {self.url.path})"
