"""A plain WSGI app serving a router, for any WSGI server, with no framework."""

import io
from collections.abc import Callable, Iterable
from http import HTTPStatus
from typing import Any
from urllib.parse import quote

from ..datastructures import Address, QueryParams, from_latin1
from ..responses import FileResponse, Response, dumps
from ..router import CompiledRoute
from ._routes import Routes
from ._sync import AfterClose, LazyChunks, WSGIRequest, run_response

_JSON_HEADERS = [("content-type", "application/json")]


class _Bounded:
    """Reads at most `length` bytes from a WSGI input, which may block if read past the end of the body."""

    def __init__(self, stream: Any, length: int):
        self._stream = stream
        self._left = length

    def read(self, size: int = -1) -> bytes:
        if self._left <= 0:
            return b""
        size = self._left if size < 0 else min(size, self._left)
        data = self._stream.read(size)
        self._left -= len(data)
        return data


def _input(environ: dict) -> Any:
    length = environ.get("CONTENT_LENGTH")
    if length:
        return _Bounded(environ["wsgi.input"], int(length))
    if environ.get("wsgi.input_terminated"):
        # the server ends the stream at the end of a chunked body
        return environ["wsgi.input"]
    return io.BytesIO()


def _host(environ: dict) -> str:
    host = environ.get("HTTP_HOST")
    if host:
        return host
    port = environ.get("SERVER_PORT", "")
    default = "443" if environ.get("wsgi.url_scheme") == "https" else "80"
    return environ.get("SERVER_NAME", "localhost") + ("" if port in ("", default) else f":{port}")


def _headers(environ: dict) -> list[tuple[str, str]]:
    out = [(k[5:].replace("_", "-").lower(), v) for k, v in environ.items() if k.startswith("HTTP_")]
    for key in ("CONTENT_TYPE", "CONTENT_LENGTH"):
        if environ.get(key):
            out.append((key.replace("_", "-").lower(), environ[key]))
    return out


class PlainWSGIRequest(WSGIRequest):
    """A request read from a WSGI environ when first used."""

    def __init__(self, environ: dict, path_params: dict):
        self.native = environ
        self.method = environ["REQUEST_METHOD"]
        self.path_params = path_params
        self.state = {}
        self._stream = LazyChunks(_input, environ)

    def _read_url(self) -> str:
        env = self.native
        path = quote(from_latin1(env.get("SCRIPT_NAME", "") + env.get("PATH_INFO", "")))
        # raw text clients sent without percent-encoding it, encoded as it would have been
        query = quote(from_latin1(env.get("QUERY_STRING", "")), safe="/?=&;:@!$'()*+,%")
        return f"{env.get('wsgi.url_scheme', 'http')}://{_host(env)}{path or '/'}" + (f"?{query}" if query else "")

    def _read_headers(self):
        return _headers(self.native)

    def _read_query(self) -> QueryParams:
        return QueryParams(from_latin1(self.native.get("QUERY_STRING", "")))

    def _read_client(self) -> Address | None:
        host = self.native.get("REMOTE_ADDR")
        if not host:
            return None
        port = self.native.get("REMOTE_PORT")
        return Address(host, int(port) if port else None)

    def _read_root_path(self) -> str:
        return from_latin1(self.native.get("SCRIPT_NAME", ""))


def _wrap(native: tuple) -> PlainWSGIRequest:
    return PlainWSGIRequest(*native)


async def _respond(response: Response, native: tuple) -> Response:
    # streaming and file responses are sent after the event loop step, by the app
    return response


def _json(data: dict | list, native: tuple) -> bytes:
    return dumps(data)


def _status(code: int) -> str:
    try:
        return f"{code} {HTTPStatus(code).phrase}"
    except ValueError:
        return f"{code} "


def _file(environ: dict, response: FileResponse) -> Iterable[bytes]:
    file = open(response.path, "rb")  # noqa: SIM115 closed by the server, or by the wrapper's close
    wrapper = environ.get("wsgi.file_wrapper")
    if wrapper is not None:
        # the server can send the file with sendfile
        return wrapper(file, response.chunk_size)
    return _FileChunks(file, response.chunk_size)


class _FileChunks:
    def __init__(self, file: Any, size: int):
        self._file = file
        self._size = size

    def __iter__(self):
        while chunk := self._file.read(self._size):
            yield chunk

    def close(self) -> None:
        self._file.close()


def app(routes: list[CompiledRoute]) -> Callable[[dict, Any], Iterable[bytes]]:
    table = Routes(routes, [], _wrap, _respond, _json)

    def wsgi(environ: dict, start_response: Any) -> Iterable[bytes]:
        method = environ["REQUEST_METHOD"]
        found = table.http(method, from_latin1(environ.get("PATH_INFO", "")) or "/")
        chunks = None
        if isinstance(found, Response):
            response = found
        else:
            call, path_params = found
            response, chunks = run_response(call((environ, path_params)))
        if isinstance(response, bytes):
            start_response("200 OK", [*_JSON_HEADERS, ("content-length", str(len(response)))])
            return [] if method == "HEAD" else [response]
        headers = response.headers.multi_items()
        if isinstance(response, FileResponse):
            body: Iterable[bytes] = [] if method == "HEAD" else _file(environ, response)
        elif chunks is not None:
            if method == "HEAD":
                # a generator closed before its first step would not give its event loop back
                next(chunks, None)
                chunks.close()
                chunks = []
            body = chunks
        else:
            body = [] if method == "HEAD" else [response.body]
            if response.status >= 200 and response.status not in (204, 304) and "content-length" not in response.headers:
                headers.append(("content-length", str(len(response.body))))
        start_response(_status(response.status), headers)
        return body if response.background is None else AfterClose(body, response.background)

    return wsgi
