import asyncio
import json
import subprocess
import sys
import threading
from collections import OrderedDict
from datetime import UTC, datetime
from enum import IntEnum
from typing import Annotated

import pytest

from baseroute import (
    URL,
    Address,
    BadRequest,
    EventSourceResponse,
    File,
    FileResponse,
    Form,
    FormData,
    HTTPException,
    HTTPStatus,
    JSONResponse,
    Method,
    NotFound,
    PlainTextResponse,
    RedirectResponse,
    Request,
    Response,
    Router,
    ServerSentEvent,
    StreamingResponse,
    TooManyRequests,
    UnsupportedMediaType,
    UploadFile,
    WebSocketClose,
)
from baseroute.baseroute import MultipartParser, unquote_pairs
from baseroute.datastructures import Headers, QueryParams, parse_cookies


async def collect(response: StreamingResponse) -> bytes:
    return b"".join([chunk async for chunk in response.body_iterator()])


def multipart(boundary: str, parts: list[tuple[str, str | None, str | None, bytes]]) -> bytes:
    out = b""
    for name, filename, content_type, data in parts:
        out += f"--{boundary}\r\n".encode()
        disposition = f'form-data; name="{name}"' + (f'; filename="{filename}"' if filename else "")
        out += f"Content-Disposition: {disposition}\r\n".encode()
        if content_type:
            out += f"Content-Type: {content_type}\r\n".encode()
        out += b"\r\n" + data + b"\r\n"
    return out + f"--{boundary}--\r\n".encode()


def chunked(data: bytes, size: int):
    async def gen():
        for i in range(0, len(data), size):
            yield data[i : i + size]

    return gen()


def test_url():
    url = URL("https://user@example.com:8443/a/b?x=1&x=2#frag")
    assert (url.scheme, url.hostname, url.port, url.path, url.query, url.fragment) == ("https", "example.com", 8443, "/a/b", "x=1&x=2", "frag")
    assert url == "https://user@example.com:8443/a/b?x=1&x=2#frag"
    assert URL("/relative").path == "/relative" and URL("").path == "/"


def test_query_params_from_string():
    query = QueryParams("a=1&a=2&b=")
    assert query["a"] == "1" and query.getall("a") == ["1", "2"] and query["b"] == ""
    assert "b" in query and "c" not in query and 1 not in query and query.get("c") is None
    with pytest.raises(KeyError):
        query["c"]


def test_query_parsing_matches_parse_qsl():
    from urllib.parse import parse_qsl

    queries = ["", "a", "a=1&&b=", "x=a+b%2Bc&y=%C3%A9&z=%E9&w=%zz", "=v&k==v&;=;", "caf\u00e9=%20+", "%e2%82%ac=%E2%82&%C3\u00e9=%4&%F0%9F%98%80"]
    # lone surrogates, which a server can decode invalid UTF-8 to, are parsed by parse_qsl itself
    queries.append("\udcff=%C3%A9")
    for query in queries:
        assert QueryParams(query).multi_items() == parse_qsl(query, keep_blank_values=True)
    # pairs a framework has already split decode as parse_qsl decodes them
    for query in queries[:-1]:
        pairs = [tuple(field.partition("=")[::2]) for field in query.split("&") if field]
        assert unquote_pairs(pairs) == parse_qsl(query, keep_blank_values=True)


def test_header_lookup_ignores_case():
    headers = Headers([("X-Token", "a"), ("x-token", "b")])
    assert headers.get("x-TOKEN") == "a" and headers.get("missing") is None and headers.get(1, "d") == "d"
    assert QueryParams([("Key", "v")]).get("key") is None


def test_request_url_query_client_cookies():
    request = Request("GET", "http://h/p?x=1", headers=[("Cookie", 'a=1; b="two"'), ("cookie", "c=3")], client=("10.0.0.1", 5000))
    assert request.path == "/p" and request.query["x"] == "1"
    assert request.client == Address("10.0.0.1", 5000)
    assert request.cookies == {"a": "1", "b": "two", "c": "3"}
    assert request.query is request.query and request.headers is request.headers and request.cookies is request.cookies
    request.headers = Headers({"X-Token": "t"})
    assert request.headers["x-token"] == "t"
    request.url, request.client = "http://h/other?y=2", None
    assert request.path == "/other" and request.client is None
    assert parse_cookies("bad; =x; k=v") == {"k": "v"}


def test_request_read_from_backend_on_first_use():
    class Lazy(Request):
        def __init__(self):
            self.method, self.path_params, self.state, self.reads = "GET", {}, {}, []

        def _read_url(self):
            self.reads.append("url")
            return "http://h/p?x=1"

        def _read_query(self):
            self.reads.append("query")
            return QueryParams("x=2")

        def _read_client(self):
            self.reads.append("client")
            return Address("10.0.0.2")

    request = Lazy()
    assert request.query["x"] == "2" and request.client == Address("10.0.0.2") and request.client.port is None
    assert request.reads == ["query", "client"]
    # once the url is read or replaced, the query comes from it
    request = Lazy()
    assert request.path == "/p" and request.query["x"] == "1" and request.reads == ["url"]
    with pytest.raises(NotImplementedError):
        Request.__new__(Request)._read_url()
    with pytest.raises(NotImplementedError):
        Request.__new__(Request)._read_client()


def test_request_streams_once():
    request = Request("POST", "/", stream=chunked(b"abcdef", 2))

    async def run():
        chunks = [c async for c in request.stream()]
        with pytest.raises(RuntimeError):
            await request.body()
        return chunks

    assert asyncio.run(run()) == [b"ab", b"cd", b"ef"]


def test_request_body_is_cached():
    request = Request("POST", "/", stream=chunked(b"hello", 2))

    async def run():
        return await request.body(), await request.text(), [c async for c in request.stream()]

    assert asyncio.run(run()) == (b"hello", "hello", [b"hello"])


def test_urlencoded_form():
    request = Request("POST", "/", headers={"content-type": "application/x-www-form-urlencoded"}, body=b"a=1&b=two+words&a=3")
    form = asyncio.run(request.form())
    assert form.getall("a") == ["1", "3"] and form["b"] == "two words"


def test_multipart_form():
    body = multipart("XyZ", [("name", None, None, b"report"), ("file", "data.csv", "text/csv", b"a,b\r\n1,2"), ("empty", "e.bin", None, b"")])
    request = Request("POST", "/", headers={"content-type": "multipart/form-data; boundary=XyZ"}, stream=chunked(body, 7))

    async def run():
        form = await request.form()
        upload = form["file"]
        return form, upload, await upload.read()

    form, upload, data = asyncio.run(run())
    assert form["name"] == "report"
    assert isinstance(upload, UploadFile)
    assert (upload.filename, upload.content_type, upload.size, data) == ("data.csv", "text/csv", 8, b"a,b\r\n1,2")
    assert form["empty"].content_type == "application/octet-stream" and form["empty"].size == 0
    asyncio.run(form.close())
    assert upload.file.closed


def test_form_errors():
    with pytest.raises(UnsupportedMediaType):
        asyncio.run(Request("POST", "/", headers={"content-type": "text/plain"}).form())
    with pytest.raises(BadRequest, match="boundary"):
        asyncio.run(Request("POST", "/", headers={"content-type": "multipart/form-data"}).form())
    with pytest.raises(BadRequest, match="malformed"):
        asyncio.run(Request("POST", "/", headers={"content-type": "multipart/form-data; boundary=x"}, body=b"garbage").form())


def parse_multipart(content_type: str, chunks: list[bytes]) -> list[tuple]:
    async def run():
        form = await Request("POST", "/", headers={"content-type": content_type}, stream=chunked_list(chunks)).form()
        items = [
            (k, (v.filename, v.content_type, v.headers.multi_items(), v.size, await v.read()) if isinstance(v, UploadFile) else v)
            for k, v in form.multi_items()
        ]
        await form.close()
        return items

    return asyncio.run(run())


def chunked_list(chunks: list[bytes]):
    async def gen():
        for chunk in chunks:
            yield chunk

    return gen()


def test_multipart_split_at_every_offset():
    body = multipart(
        "XyZ", [("name", None, None, b"report"), ("file", "data.csv", "text/csv", b"a,b\r\n--XyZ-\r\n1,2\r\n--Xy"), ("empty", "e.bin", None, b"")]
    )
    whole = parse_multipart("multipart/form-data; boundary=XyZ", [body])
    assert whole[1] == (
        "file",
        (
            "data.csv",
            "text/csv",
            [("Content-Disposition", 'form-data; name="file"; filename="data.csv"'), ("Content-Type", "text/csv")],
            22,
            b"a,b\r\n--XyZ-\r\n1,2\r\n--Xy",
        ),
    )
    for i in range(len(body) + 1):
        assert parse_multipart("multipart/form-data; boundary=XyZ", [body[:i], body[i:]]) == whole, i
    assert parse_multipart("multipart/form-data; boundary=XyZ", [body[i : i + 1] for i in range(len(body))]) == whole


def test_multipart_large_parts_of_a_chunk():
    # parts of a chunk of at least 4 KiB are passed on as views of it instead of copies
    first = bytes(range(256)) * 40 + b"\r\n--XyZ-"
    second = b"y" * 5000
    body = multipart("XyZ", [("a", "a.bin", None, first), ("small", "s.bin", None, b"tiny"), ("b", "b.bin", None, second)])
    expected = [("a", first), ("small", b"tiny"), ("b", second)]
    for chunks in ([body], [body[:3000], body[3000:]], [body[:-6000], body[-6000:]], [body[i : i + 4096] for i in range(0, len(body), 4096)]):
        assert [(k, v[4]) for k, v in parse_multipart("multipart/form-data; boundary=XyZ", chunks)] == expected
    contents = [type(e) for e in MultipartParser(b"XyZ", 10, 10, 1024).feed(body) if not isinstance(e, tuple | None)]
    # the first file arrives in two parts, split where its contents look like the start of a boundary
    assert contents == [memoryview, bytes, bytes, memoryview]


def test_multipart_edge_cases():
    def parse(body: bytes, content_type: str = "multipart/form-data; boundary=b") -> list[tuple]:
        return parse_multipart(content_type, [body])

    # preamble and epilogue are ignored, boundary lines may be padded
    assert parse(b"preamble\r\n--b \t\r\nContent-Disposition: form-data; name=a\r\n\r\n1\r\n--b--\r\nepilogue") == [("a", "1")]
    # quoted boundary, parameter names in any case
    assert parse(b'--a;b\r\nContent-Disposition: form-data; NAME="x"\r\n\r\n1\r\n--a;b--', 'Multipart/Form-Data; Boundary="a;b"') == [("x", "1")]
    # RFC 2231 `filename*` is ignored, so a part with only `filename*` is a field
    assert parse(b"--b\r\nContent-Disposition: form-data; name=f; filename*=UTF-8''%E2%82%AC.txt\r\n\r\nx\r\n--b--") == [("f", "x")]
    upload = parse(b'--b\r\nContent-Disposition: form-data; name=f; filename="C:\\\\dir\\\\a.txt"; filename*=x\r\n\r\nx\r\n--b--')[0][1]
    assert upload[0] == "a.txt" and upload[1] == "application/octet-stream"
    # empty parts, UTF-8 names, and a body that ends early keeps the complete parts
    assert parse(b"--b\r\n\r\n\r\n--b\r\nContent-Disposition: form-data; name=\xc3\xa9\r\n\r\n\xc3\xa9\r\n--b\r\n\r\ncut") == [("", ""), ("é", "é")]
    assert parse(b"") == [] and parse(b"\r\n--b--") == []


@pytest.mark.parametrize(
    "body",
    [
        b"--c\r\n",
        b"--b\r\nNo colon\r\n",
        b"--b\r\nA: v\nB: w\r\n",
        b"--b\r\n" + b"A: v\r\n" * 9,
        b"--b\r\nA: " + b"v" * 5000 + b"\r\n",
        b"--b\r\n\r\n1\r\n--b x",
        b"--b\r\nContent-Disposition: form-data; name=a\r\n\r\n\xff\r\n--b--",
    ],
)
def test_malformed_multipart(body):
    with pytest.raises(BadRequest, match="malformed"):
        parse_multipart("multipart/form-data; boundary=b", [body])


def test_long_multipart_boundary():
    with pytest.raises(BadRequest, match="longer than 256"):
        parse_multipart("multipart/form-data; boundary=" + "b" * 257, [b""])


def form_with_limits(content_type: str, chunks, **limits) -> FormData:
    stream = chunks if not isinstance(chunks, list) else chunked_list(chunks)
    return asyncio.run(Request("POST", "/", headers={"content-type": content_type}, stream=stream).form(**limits))


MULTIPART = "multipart/form-data; boundary=b"
URLENCODED = "application/x-www-form-urlencoded"


def test_multipart_limits_reached_and_exceeded():
    def body(fields: int, files: int, size: int) -> bytes:
        return multipart("b", [("a", None, None, b"v" * size)] * fields + [("f", "x.bin", None, b"file contents" * 100)] * files)

    limits = {"max_files": 2, "max_fields": 3, "max_part_size": 2048}
    form = form_with_limits(MULTIPART, [body(3, 2, 2048)], **limits)
    assert len(form.getall("a")) == 3 and len(form.getall("f")) == 2
    with pytest.raises(BadRequest, match=r"'Too many fields\. Maximum number of fields is 3\.'"):
        form_with_limits(MULTIPART, [body(4, 0, 1)], **limits)
    with pytest.raises(BadRequest, match=r"'Too many files\. Maximum number of files is 2\.'"):
        form_with_limits(MULTIPART, [body(0, 3, 1)], **limits)
    with pytest.raises(BadRequest, match=r"'Part exceeded maximum size of 2KB\.'") as e:
        form_with_limits(MULTIPART, [body(1, 0, 2049)], **limits)
    assert e.value.status == 400


def test_many_tiny_fields():
    many = multipart("b", [("a", None, None, b"")] * 1000)
    assert len(form_with_limits(MULTIPART, [many]).getall("a")) == 1000
    with pytest.raises(BadRequest, match="Maximum number of fields is 1000"):
        form_with_limits(MULTIPART, [multipart("b", [("a", None, None, b"")] * 1001)])
    assert len(form_with_limits(URLENCODED, [b"&".join([b"a="] * 1000)]).getall("a")) == 1000
    # empty fields do not count, and fields split across chunks count once
    assert len(form_with_limits(URLENCODED, [b"a=1&&", b"&a", b"=2&"], max_fields=2).getall("a")) == 2
    with pytest.raises(BadRequest, match="Maximum number of fields is 1000"):
        form_with_limits(URLENCODED, [b"&".join([b"a="] * 1001)])
    with pytest.raises(BadRequest, match="Maximum number of fields is 2"):
        form_with_limits(URLENCODED, [b"a=1&b=2&c=3&d"], max_fields=2)


def endless(head: bytes, filler: bytes, pulled: list[int]):
    async def gen():
        yield head
        while True:
            pulled[0] += 1
            yield filler

    return gen()


def test_large_field_stops_parsing_at_the_limit():
    pulled = [0]
    with pytest.raises(BadRequest, match="Part exceeded maximum size of 1024KB"):
        form_with_limits(MULTIPART, endless(b"--b\r\nContent-Disposition: form-data; name=a\r\n\r\n", b"v" * 65536, pulled))
    assert pulled[0] == 17
    pulled = [0]
    with pytest.raises(BadRequest, match="Field exceeded maximum size of 1024KB"):
        form_with_limits(URLENCODED, endless(b"a=", b"v" * 65536, pulled))
    assert pulled[0] == 16
    # a file is not held in memory, so its size has no limit
    big = multipart("b", [("f", "x.bin", None, b"v" * (3 * 1024 * 1024))])
    assert form_with_limits(MULTIPART, [big[i : i + 65536] for i in range(0, len(big), 65536)])["f"].size == 3 * 1024 * 1024


def test_urlencoded_field_size():
    assert form_with_limits(URLENCODED, [b"a=12", b"34&b=1"], max_part_size=6) == FormData([("a", "1234"), ("b", "1")])
    with pytest.raises(BadRequest, match="Field exceeded"):
        form_with_limits(URLENCODED, [b"a=12", b"345&b=1"], max_part_size=6)
    with pytest.raises(BadRequest, match="Field exceeded"):
        form_with_limits(URLENCODED, [b"b=1&a=12345&b=1"], max_part_size=6)


def test_form_limits_on_handler_parameters():
    router = Router()

    @router.post("/form")
    def form(data: Annotated[FormData, Form(max_fields=1)]):
        return dict(data)

    @router.post("/file")
    def file(upload: Annotated[UploadFile, File(alias="doc", max_files=1)], other: UploadFile | None = None):
        return {"name": upload.filename}

    def post(path: str, body: bytes, content_type: str = MULTIPART):
        routes, _ = router.compile()
        (route,) = [r for r in routes if r.pattern.template == path]
        return asyncio.run(route.dispatch(Request("POST", path, headers={"content-type": content_type}, body=body)))

    assert json.loads(post("/form", b"a=1", URLENCODED).body) == {"a": "1"}
    r = post("/form", b"a=1&b=2", URLENCODED)
    assert r.status == 400 and r.body == b"Too many fields. Maximum number of fields is 1."
    assert json.loads(post("/file", multipart("b", [("doc", "a.txt", None, b"x")])).body) == {"name": "a.txt"}
    # the limit applies to the parameter without a marker too: the form is parsed once
    r = post("/file", multipart("b", [("doc", "a.txt", None, b"x"), ("other", "b.txt", None, b"y")]))
    assert r.body == b"Too many files. Maximum number of files is 1."


def test_form_markers_checked_at_compile():
    def conflict(a: Annotated[UploadFile, File(max_files=1)], b: Annotated[UploadFile, File(max_files=2)]): ...

    def field(name: Annotated[str, Form()]): ...

    def file(upload: Annotated[FormData, File()]): ...

    for handler, message in [
        (conflict, "different form limits"),
        (field, r"Form\(\) is for FormData parameters, not name"),
        (file, r"File\(\) is for UploadFile parameters, not upload"),
    ]:
        router = Router()
        router.post("/")(handler)
        with pytest.raises(TypeError, match=message):
            router.compile()


def test_body_injection():
    router = Router()

    @router.post("/raw")
    def raw(body: bytes):
        return {"len": len(body)}

    @router.post("/json")
    def as_json(payload: dict[str, int]):
        return payload

    @router.post("/form")
    def as_form(form: FormData, file: UploadFile, note: str = "none"):
        return {"fields": sorted(form), "file": file.filename, "note": note}

    routes = {r.pattern.template: r for r in router.compile()[0]}

    def post(path, body, content_type="application/json"):
        return asyncio.run(routes[path].dispatch(Request("POST", path, headers={"content-type": content_type}, body=body)))

    assert post("/raw", b"12345").text == '{"len":5}'
    assert post("/json", b'{"a": 1}').text == '{"a":1}'
    assert post("/json", b"{").status == 422
    body = multipart("b", [("file", "x.txt", "text/plain", b"x")])
    assert post("/form", body, "multipart/form-data; boundary=b").text == '{"fields":["file"],"file":"x.txt","note":"none"}'
    missing = post("/form", multipart("b", [("other", None, None, b"1")]), "multipart/form-data; boundary=b")
    assert missing.status == 422 and json.loads(missing.body)["detail"][0]["loc"] == ["file", "file"]


def test_response_types():
    assert PlainTextResponse("hi").headers["content-type"] == "text/plain; charset=utf-8"
    assert Response(b"x").headers.get("content-type") is None
    assert JSONResponse({"a": "é"}).body == '{"a":"é"}'.encode()
    redirect = RedirectResponse("/a b?x=1")
    assert redirect.status == 307 and redirect.headers["location"] == "/a%20b?x=1"
    assert Response(status=HTTPStatus.CREATED).status == 201


def test_json_encoding(monkeypatch):
    import baseroute.responses

    class Flag(IntEnum):
        ON = 1

    class Ratio(float):
        pass

    def stdlib(value):
        return json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode()

    common = [
        {"a": [1, -(2**63), 2**63 - 1, 2.5, 0.1 + 0.2, 1e16, None, True, False], "é": '\u2028\x00\x1f"\\\n\r\t\b\f'},
        "text",
        3,
        [(1, 2)],
        {},
        [],
        Flag.ON,
        OrderedDict(a=1),
    ]
    # what xorjson rejects is encoded by Python's json: big integers, non-string keys, float subclasses
    rejected = [2**64, {1: "a", None: 2, 1.5: 3, False: 4}, Ratio(0.5)]
    assert [JSONResponse(v).body for v in common + rejected] == [stdlib(v) for v in common + rejected]
    if baseroute.responses.xorjson is not None:
        # xorjson writes NaN and infinity as null, and small floats without an exponent
        assert JSONResponse([float("nan"), float("-inf"), 1e-05]).body == b"[null,null,0.00001]"
    # datetimes and dataclasses fail as they do with Python's json
    with pytest.raises(TypeError, match="not JSON serializable"):
        JSONResponse({"at": datetime(2030, 1, 1)})
    # without xorjson, Python's json encodes everything
    monkeypatch.setattr(baseroute.responses, "xorjson", None)
    assert [JSONResponse(v).body for v in common + rejected] == [stdlib(v) for v in common + rejected]
    assert JSONResponse([float("nan"), 1e-05]).body == b"[NaN,1e-05]"
    with pytest.raises(TypeError, match="not JSON serializable"):
        JSONResponse({"a": object()})


def test_json_encoding_without_xorjson():
    # as on platforms without an xorjson wheel
    code = "import sys; sys.modules['xorjson'] = None; from baseroute import JSONResponse; print(JSONResponse([float('nan'), 1e-05]).body.decode())"
    assert subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout == "[NaN,1e-05]\n"


def test_cookies():
    response = Response()
    response.set_cookie("s", "v", max_age=60, httponly=True, secure=True, samesite="strict", domain="example.com")
    response.set_cookie("t", "1", expires=datetime(2030, 1, 1, tzinfo=UTC), samesite=None)
    response.delete_cookie("old")
    first, second, third = response.headers.getall("set-cookie")
    assert first == "s=v; Domain=example.com; HttpOnly; Max-Age=60; Path=/; SameSite=strict; Secure"
    assert second == "t=1; expires=Tue, 01 Jan 2030 00:00:00 GMT; Path=/"
    assert third.startswith('old=""; expires=') and "Max-Age=0" in third


def test_streaming_response_sync_and_async():
    async def agen():
        yield "a"
        yield b"b"

    assert asyncio.run(collect(StreamingResponse(agen()))) == b"ab"
    assert asyncio.run(collect(StreamingResponse(iter(["c", b"d"])))) == b"cd"


def test_sync_stream_iterator_closed_when_stream_stops_early():
    waiting, release, closed = threading.Event(), threading.Event(), threading.Event()

    def chunks():
        try:
            yield "a"
            waiting.set()
            release.wait(5)
            yield "b"
        finally:
            closed.set()

    async def cancel_while_iterating():
        body = StreamingResponse(chunks()).body_iterator()
        assert await anext(body) == b"a"
        task = asyncio.ensure_future(anext(body))
        assert await asyncio.to_thread(waiting.wait, 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        # close() waits for the next() still running in its thread
        assert not closed.is_set()
        release.set()
        assert await asyncio.to_thread(closed.wait, 5)

    async def abandon():
        body = StreamingResponse(chunks()).body_iterator()
        assert await anext(body) == b"a"
        await body.aclose()
        assert await asyncio.to_thread(closed.wait, 5)

    asyncio.run(cancel_while_iterating())
    closed.clear()
    asyncio.run(abandon())


def test_file_response(tmp_path):
    path = tmp_path / "report.csv"
    path.write_bytes(b"a" * 100_000)
    response = FileResponse(path, filename="résumé.csv")
    assert response.headers["content-type"] == "text/csv"
    assert response.headers["content-length"] == "100000"
    assert response.headers["content-disposition"] == "attachment; filename*=utf-8''r%C3%A9sum%C3%A9.csv"
    assert asyncio.run(collect(response)) == b"a" * 100_000
    assert FileResponse(tmp_path / "report.csv", media_type="text/plain").headers["content-type"] == "text/plain"


def test_server_sent_events():
    assert ServerSentEvent("a\nb", event="e", id="1", retry=5, comment="hi").encode() == b": hi\nevent: e\nid: 1\nretry: 5\ndata: a\ndata: b\n\n"
    assert ServerSentEvent(comment="keepalive").encode() == b": keepalive\n\n"
    assert ServerSentEvent("").encode() == b"data: \n\n"

    async def events():
        yield {"n": 1}
        yield ServerSentEvent("x", event="done")

    response = EventSourceResponse(events())
    assert response.headers["content-type"] == "text/event-stream"
    assert response.headers["cache-control"] == "no-cache"
    assert asyncio.run(collect(response)) == b'data: {"n":1}\n\nevent: done\ndata: x\n\n'
    assert asyncio.run(collect(EventSourceResponse(["plain"]))) == b"data: plain\n\n"


def test_http_exceptions():
    assert NotFound().status == 404 and NotFound().detail == "Not Found"
    limited = TooManyRequests({"retry": 5}, headers={"retry-after": "5"}).to_response()
    assert (limited.status, limited.text, limited.headers["retry-after"]) == (429, '{"retry":5}', "5")
    assert isinstance(BadRequest(), HTTPException)
    assert HTTPException().status == 500


def test_enums():
    assert Method.GET == "GET" and WebSocketClose.POLICY_VIOLATION == 1008
    router = Router()
    router.route("/a", methods=[Method.GET, "post"])(lambda: "ok")
    assert router.compile()[0][0].methods == ("GET", "POST")


def test_async_stream_closed_with_body_iterator():
    closed = []

    async def chunks():
        try:
            yield "a"
            yield "b"
        finally:
            closed.append(True)

    async def stop_early(response):
        body = response.body_iterator()
        assert await anext(body)
        await body.aclose()

    asyncio.run(stop_early(StreamingResponse(chunks())))
    asyncio.run(stop_early(EventSourceResponse(chunks())))
    assert closed == [True, True]


def test_wsgi_query_is_decoded_as_utf8():
    flask = pytest.importorskip("flask")
    falcon = pytest.importorskip("falcon")
    from werkzeug.test import EnvironBuilder

    from baseroute.backends.falcon import FalconRequest
    from baseroute.backends.flask import FlaskRequest

    # WSGI passes the raw bytes of the query as latin-1 characters
    environ = EnvironBuilder(path="/items").get_environ()
    environ["QUERY_STRING"] = "q=\xc3\xa9&p=%C3%A9&s=a+b"
    expected = [("q", "é"), ("p", "é"), ("s", "a b")]
    assert FlaskRequest(flask.Request(environ), {}).query.multi_items() == expected
    assert FalconRequest(falcon.Request(environ), {}, None).query.multi_items() == expected


def test_tornado_query_is_decoded_as_utf8():
    pytest.importorskip("tornado")
    from types import SimpleNamespace

    from tornado.httputil import HTTPHeaders, HTTPServerRequest, RequestStartLine

    from baseroute.backends.tornado import TornadoRequest

    # Tornado, like WSGI, passes the raw bytes of the query as latin-1 characters
    native = HTTPServerRequest(start_line=RequestStartLine("GET", "/items?q=\xc3\xa9&p=%C3%A9", "HTTP/1.1"), headers=HTTPHeaders(host="x"))
    handler = SimpleNamespace(request=native, path_kwargs={})
    assert TornadoRequest(handler, b"", None).query.multi_items() == [("q", "é"), ("p", "é")]  # ty: ignore[invalid-argument-type]
