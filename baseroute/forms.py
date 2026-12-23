from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import parse_qsl

from .baseroute import FormLimitError, MultipartParser, parse_options_header
from .datastructures import FormData, Headers, UploadFile
from .exceptions import BadRequest, UnsupportedMediaType

__all__ = ("check_limits", "parse_form")


async def parse_form(content_type: str, chunks: AsyncIterator[bytes], *, max_files: int, max_fields: int, max_part_size: int) -> FormData:
    """Parse an `application/x-www-form-urlencoded` or `multipart/form-data` body, stopping at the first limit it crosses."""
    media_type, options = parse_options_header(content_type.encode("latin-1"))
    if media_type == b"application/x-www-form-urlencoded":
        return await _parse_urlencoded(chunks, max_fields, max_part_size)
    if media_type == b"multipart/form-data":
        boundary = options.get(b"boundary")
        if not boundary:
            raise BadRequest("multipart body without a boundary")
        return await _parse_multipart(boundary, chunks, max_files, max_fields, max_part_size)
    raise UnsupportedMediaType(f"cannot parse a form from {content_type or 'a body without a content type'}")


def _too_many(kind: str, limit: int) -> BadRequest:
    return BadRequest(f"Too many {kind}. Maximum number of {kind} is {limit}.")


def _too_large(kind: str, limit: int) -> BadRequest:
    return BadRequest(f"{kind} exceeded maximum size of {limit // 1024}KB.")


async def _parse_urlencoded(chunks: AsyncIterator[bytes], max_fields: int, max_part_size: int) -> FormData:
    # complete fields, without the empty ones of `a=1&&b=2`, and the field still arriving
    fields: list[bytes | bytearray] = []
    field = bytearray()
    async for chunk in chunks:
        if b"&" not in chunk:
            field += chunk
        else:
            first, *parts, last = chunk.split(b"&")
            field += first
            if len(field) > max_part_size or any(len(part) > max_part_size for part in parts):
                raise _too_large("Field", max_part_size)
            fields += filter(None, (field, *parts))
            field = bytearray(last)
            if len(fields) > max_fields:
                raise _too_many("fields", max_fields)
        if len(field) > max_part_size:
            raise _too_large("Field", max_part_size)
    if field:
        fields.append(field)
        if len(fields) > max_fields:
            raise _too_many("fields", max_fields)
    return FormData(parse_qsl(b"&".join(fields).decode("latin-1"), keep_blank_values=True))


async def _parse_multipart(boundary: bytes, chunks: AsyncIterator[bytes], max_files: int, max_fields: int, max_part_size: int) -> FormData:
    items: list[tuple[str, str | UploadFile]] = []
    name: str = ""
    upload: Any = None
    try:
        parser = MultipartParser(boundary, max_files, max_fields, max_part_size)
        async for chunk in chunks:
            for event in parser.feed(chunk):
                if isinstance(event, (bytes, memoryview)):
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
    except FormLimitError as e:
        raise BadRequest(str(e)) from None
    except ValueError as e:
        raise BadRequest(f"malformed multipart body: {e}") from None
    return FormData(items)


def check_limits(form: FormData, max_files: int, max_fields: int, max_part_size: int) -> FormData:
    """Check a multipart form a framework parsed itself against the limits `parse_form` applies as it reads."""
    files = [v for _, v in form.multi_items() if isinstance(v, UploadFile)]
    fields = [v for _, v in form.multi_items() if not isinstance(v, UploadFile)]
    if len(files) > max_files:
        raise _too_many("files", max_files)
    if len(fields) > max_fields:
        raise _too_many("fields", max_fields)
    if any(len(v.encode()) > max_part_size for v in fields):
        raise _too_large("Part", max_part_size)
    return form
