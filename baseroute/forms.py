from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import parse_qsl

from python_multipart.exceptions import FormParserError
from python_multipart.multipart import MultipartParser, parse_options_header

from .datastructures import FormData, Headers, UploadFile
from .exceptions import BadRequest, UnsupportedMediaType

__all__ = ("parse_form",)


async def parse_form(content_type: str, chunks: AsyncIterator[bytes]) -> FormData:
    """Parse an `application/x-www-form-urlencoded` or `multipart/form-data` body."""
    media_type, options = parse_options_header(content_type)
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
    headers: list[tuple[str, str]] = []
    field, value = bytearray(), bytearray()
    current: dict[str, Any] = {}

    def on_part_begin() -> None:
        headers.clear()
        current.clear()

    def on_header_field(data: bytes, start: int, end: int) -> None:
        field.extend(data[start:end])

    def on_header_value(data: bytes, start: int, end: int) -> None:
        value.extend(data[start:end])

    def on_header_end() -> None:
        headers.append((field.decode("latin-1"), value.decode("latin-1")))
        field.clear()
        value.clear()

    def on_headers_finished() -> None:
        part_headers = Headers(headers)
        _, options = parse_options_header(part_headers.get("content-disposition", ""))
        current["name"] = options.get(b"name", b"").decode()
        if b"filename" in options:
            content_type = part_headers.get("content-type", "application/octet-stream")
            current["file"] = UploadFile(options[b"filename"].decode(), content_type=content_type, headers=part_headers)
        else:
            current["data"] = bytearray()

    def on_part_data(data: bytes, start: int, end: int) -> None:
        if "file" in current:
            current["file"].file.write(data[start:end])
            current["file"].size += end - start
        else:
            current["data"].extend(data[start:end])

    def on_part_end() -> None:
        if "file" in current:
            current["file"].file.seek(0)
            items.append((current["name"], current["file"]))
        else:
            items.append((current["name"], current["data"].decode()))

    parser = MultipartParser(
        boundary,
        {
            "on_part_begin": on_part_begin,
            "on_header_field": on_header_field,
            "on_header_value": on_header_value,
            "on_header_end": on_header_end,
            "on_headers_finished": on_headers_finished,
            "on_part_data": on_part_data,
            "on_part_end": on_part_end,
        },
    )
    try:
        async for chunk in chunks:
            parser.write(chunk)
        parser.finalize()
    except FormParserError as e:
        raise BadRequest(f"malformed multipart body: {e}") from None
    return FormData(items)
