from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import parse_qsl

from .baseroute import MultipartParser, parse_options_header
from .datastructures import FormData, Headers, UploadFile
from .exceptions import BadRequest, UnsupportedMediaType

__all__ = ("parse_form",)


async def parse_form(content_type: str, chunks: AsyncIterator[bytes]) -> FormData:
    """Parse an `application/x-www-form-urlencoded` or `multipart/form-data` body."""
    media_type, options = parse_options_header(content_type.encode("latin-1"))
    if media_type == b"application/x-www-form-urlencoded":
        body = b"".join([chunk async for chunk in chunks])
        return FormData(parse_qsl(body.decode("latin-1"), keep_blank_values=True))
    if media_type == b"multipart/form-data":
        boundary = options.get(b"boundary")
        if not boundary:
            raise BadRequest("multipart body without a boundary")
        return await _parse_multipart(boundary, chunks)
    raise UnsupportedMediaType(f"cannot parse a form from {content_type or 'a body without a content type'}")


async def _parse_multipart(boundary: bytes, chunks: AsyncIterator[bytes]) -> FormData:
    items: list[tuple[str, str | UploadFile]] = []
    name: str = ""
    upload: Any = None
    try:
        parser = MultipartParser(boundary)
        async for chunk in chunks:
            for event in parser.feed(chunk):
                if isinstance(event, bytes):
                    upload.file.write(event)
                    upload.size += len(event)
                elif event is None:
                    upload.file.seek(0)
                    items.append((name, upload))
                elif len(event) == 2:
                    items.append(event)
                else:
                    name, filename, content_type, headers = event
                    upload = UploadFile(filename, content_type=content_type, headers=Headers(headers))
        parser.finish()
    except ValueError as e:
        raise BadRequest(f"malformed multipart body: {e}") from None
    return FormData(items)
