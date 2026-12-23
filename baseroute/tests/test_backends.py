import asyncio
import importlib.util
import json
import logging
import socket
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

httpx = pytest.importorskip("httpx")
ws_client = pytest.importorskip("websockets.sync.client")
ws_exceptions = pytest.importorskip("websockets.exceptions")

from apps import BACKENDS

REQUIRES = {
    "fastapi": "fastapi",
    "starlette": "starlette",
    "flask": "flask_sock",
    "quart": "quart",
    "tornado": "tornado",
    "robyn": "robyn",
    "robyn-native-json": "robyn",
    "falcon": "falcon",
}
REQUIRES["falcon-asgi"] = "falcon"
REQUIRES["aiohttp"] = "aiohttp"
REQUIRES["litestar"] = "litestar"
REQUIRES["asgi"] = "uvicorn"
REQUIRES["wsgi"] = "werkzeug"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# backends with a root path: ASGI `root_path` or WSGI `SCRIPT_NAME`
ROOT_PATH_BACKENDS = ("fastapi", "starlette", "flask", "quart", "falcon", "falcon-asgi", "litestar", "asgi", "wsgi")


@pytest.fixture(scope="module", params=BACKENDS)
def server(request):
    yield from _serve(request.param)


@pytest.fixture(scope="module", params=ROOT_PATH_BACKENDS)
def proxied(request):
    """A server run as if behind a proxy that serves it under /proxy and strips that prefix."""
    yield from _serve(request.param, "/proxy")


def _serve(backend: str, *args: str):
    if importlib.util.find_spec(REQUIRES[backend]) is None:
        pytest.skip(f"{REQUIRES[backend]} not installed")
    port = _free_port()
    proc = subprocess.Popen([sys.executable, str(Path(__file__).parent / "apps.py"), backend, str(port), *args])
    deadline = time.monotonic() + 30
    while True:
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            break
        except OSError:
            if proc.poll() is not None or time.monotonic() > deadline:
                proc.kill()
                pytest.fail(f"{backend} server did not start")
            time.sleep(0.1)
    with httpx.Client(base_url=f"http://127.0.0.1:{port}") as client:
        yield backend, port, client
    proc.terminate()
    try:
        proc.wait(5)
    except subprocess.TimeoutExpired:
        proc.kill()


def test_html_index(server):
    _, _, client = server
    r = client.get("/")
    assert r.status_code == 200
    assert r.text == "<h1>baseroute</h1>"
    assert r.headers["content-type"].startswith("text/html")


def test_no_etag(server):
    _, _, client = server
    r = client.get("/api/items/1")
    assert "etag" not in r.headers
    assert client.get("/api/items/1", headers={"if-none-match": '"x"'}).status_code == 200


def test_path_and_query_params(server):
    _, _, client = server
    r = client.get("/api/items/42", params={"q": "hello", "limit": "3"})
    assert r.status_code == 200
    assert r.json() == {"id": 42, "q": "hello", "limit": 3}
    assert r.headers["x-baseroute"] == "GET"
    assert client.get("/api/items/42").json() == {"id": 42, "q": None, "limit": 10}


def test_encoded_query(server):
    _, _, client = server
    assert client.get("/api/items/1", params={"q": "a b+c&d"}).json()["q"] == "a b+c&d"


def test_bad_params(server):
    _, _, client = server
    assert client.get("/api/items/abc").status_code == 404
    invalid = client.get("/api/items/1", params={"limit": "many"})
    assert invalid.status_code == 422
    assert [e["loc"] for e in invalid.json()["detail"]] == [["query", "limit"]]
    assert client.post("/api/items", content=b"{nope").status_code == 422
    assert client.delete("/api/items/0").status_code == 404


def test_methods_share_a_path(server):
    _, _, client = server
    r = client.delete("/api/items/7")
    assert r.status_code == 204
    assert r.headers["x-baseroute"] == "DELETE"


def test_json_body_status_and_headers(server):
    _, _, client = server
    r = client.post("/api/items", json={"name": "widget"})
    assert r.status_code == 201
    assert r.json() == {"name": "widget"}
    assert r.headers["location"] == "/api/items/1"


def test_path_converter(server):
    _, _, client = server
    r = client.get("/api/files/a/b/c.txt")
    assert r.status_code == 200
    assert r.text == "a/b/c.txt"


def test_raw_query_bytes(server):
    backend, port, _ = server
    if backend in ("flask", "falcon", "wsgi"):
        pytest.skip("Werkzeug's development server encodes raw query bytes twice, before the app sees them")
    # clients percent-encode non-ASCII query text; sent raw, it must decode the same, or the server refuses it
    with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
        sock.sendall(b"GET /api/items/1?q=\xc3\xa9 HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
        data = b""
        while chunk := sock.recv(65536):
            data += chunk
    head, _, body = data.partition(b"\r\n\r\n")
    status = int(head.split()[1])
    if status == 400:
        return
    assert status == 200
    assert json.loads(body)["q"] == "é"


def test_path_params_are_decoded(server):
    _, _, client = server
    assert client.get("/api/words/a%20b%3Ac%C3%A9+").text == "a b:cé+"
    assert client.get("/api/files/a%20b/c.txt").text == "a b/c.txt"


def test_route_with_several_methods(server):
    _, _, client = server
    for method in ("PUT", "PATCH"):
        r = client.request(method, "/api/echo", content=b"payload", headers={"X-Test": "yes"})
        assert r.json() == {"method": method, "body": "payload", "header": "yes"}


# the status for a path that differs from a route's only by a trailing slash: (`/api/slashed`, `/api/admin/`)
SLASH_MISMATCH = {
    "fastapi": (307, 307),
    "starlette": (307, 307),
    "flask": (308, 404),
    "quart": (308, 404),
    "robyn": (200, 200),
    "robyn-native-json": (200, 200),
    "litestar": (200, 200),
}


def test_trailing_slash(server):
    backend, port, client = server
    assert client.get("/api/slashed/").text == "slashed"
    unslashed = client.get("/api/slashed")
    slashed = client.get("/api/admin/", headers={"authorization": "secret"})
    assert (unslashed.status_code, slashed.status_code) == SLASH_MISMATCH.get(backend, (404, 404))
    if unslashed.is_redirect:
        assert unslashed.headers["location"] == f"http://127.0.0.1:{port}/api/slashed/"


def test_http_exception_passes_through_middleware(server):
    _, _, client = server
    r = client.get("/api/teapot")
    assert r.status_code == 418
    assert r.json() == {"error": "teapot"}
    assert r.headers["x-baseroute"] == "GET"


def test_nested_router_middleware(server):
    _, _, client = server
    denied = client.get("/api/admin")
    assert denied.status_code == 401
    assert denied.headers["x-baseroute"] == "GET"
    allowed = client.get("/api/admin", headers={"authorization": "secret"})
    assert allowed.status_code == 200
    assert allowed.text == "admin"


def test_url_and_client(server):
    _, _, client = server
    assert client.get("/api/whoami", params={"a": "1"}).json() == {
        "path": "/api/whoami",
        "root_path": "",
        "query": "a=1",
        "host": "127.0.0.1",
        "client": "127.0.0.1",
    }


def test_request_details(server):
    _, _, client = server
    r = client.get(
        "/api/inspect?a=1&a=2&b=x%2By+z&c=%C3%A9&d=&e&%C3%A9=k", headers=[("X-Multi", "one"), ("x-multi", "two"), ("cookie", 'a=1; b="q"')]
    )
    seen = r.json()
    # Robyn reorders the query
    assert sorted(seen["query"]) == [["a", "1"], ["a", "2"], ["b", "x+y z"], ["c", "é"], ["d", ""], ["e", ""], ["é", "k"]]
    assert seen["lookup"] == ["1", "x+y z", "é", "k", None]
    # WSGI servers and Falcon join repeated headers into one
    assert ",".join(v for k, v in seen["headers"] if k.lower() == "x-multi") == "one,two"
    assert seen["cookies"] == {"a": "1", "b": "q"}
    assert seen["client"] == "127.0.0.1"
    assert seen["url"].startswith(f"http://127.0.0.1:{client.base_url.port}/api/inspect?")
    assert seen["body"] == ["", ""]
    assert client.post("/api/inspect", content=b"abc").json()["body"] == ["abc", "abc", "abc"]


def test_native_json(server):
    backend, _, client = server
    r = client.get("/big-integer")
    if backend == "robyn-native-json":
        # Robyn encodes the dict itself, and cannot encode integers beyond 64 bits
        assert r.status_code == 500
    else:
        assert r.headers["content-type"].startswith("application/json")
        assert r.text == '{"value":18446744073709551616}'


def test_cookies(server):
    _, _, client = server
    r = client.get("/api/cookies", headers={"cookie": "session=xyz; other=1"})
    assert r.text == "xyz"
    cookies = r.headers.get_list("set-cookie")
    assert any(c.startswith("session=abc") and "HttpOnly" in c for c in cookies)
    assert any(c.startswith("theme=dark") for c in cookies)


def test_redirect(server):
    _, _, client = server
    r = client.get("/api/old")
    assert r.status_code == 307
    assert r.headers["location"] == "/api/items/1"


def test_streaming_response(server):
    _, _, client = server
    with client.stream("GET", "/api/stream") as r:
        assert r.status_code == 200
        assert b"".join(r.iter_bytes()) == b"chunk0;chunk1;chunk2;"


def test_requests_after_client_leaves_mid_stream(server):
    backend, port, client = server
    with socket.create_connection(("127.0.0.1", port)) as sock:
        sock.sendall(b"GET /api/endless-async HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
        assert sock.recv(4096)
        _until(lambda: client.get("/api/endless-async/open").json()["open"] == 1)
    if backend in ("falcon-asgi", "aiohttp"):
        # those two keep running the generator after the client has gone, so end it here
        client.post("/api/endless-async/stop")
    _until(lambda: client.get("/api/endless-async/open").json()["open"] == 0)
    with client.stream("GET", "/api/stream") as r:
        assert b"".join(r.iter_bytes()) == b"chunk0;chunk1;chunk2;"
    assert client.get("/api/events").text == 'event: greeting\nid: 1\ndata: hello\n\ndata: {"n":2}\n\n'
    assert client.get("/api/items/1").json()["id"] == 1


def test_context_does_not_leak_between_requests(server):
    _, _, client = server
    assert [client.get("/api/context").json() for _ in range(3)] == [{"previous": None}] * 3


@pytest.mark.parametrize("wait", [False, True])
def test_asyncio_in_handlers(server, wait):
    _, _, client = server
    assert client.get("/api/asyncio", params={"wait": wait}).json() == {"task": True, "running": True, "timed_out": wait}


def test_background_task_runs(server):
    _, _, client = server
    assert client.get("/api/background").status_code == 204
    _until(lambda: client.get("/api/background/ran").json()["ran"])


def test_server_sent_events(server):
    _, _, client = server
    r = client.get("/api/events")
    assert r.headers["content-type"].startswith("text/event-stream")
    assert r.text == 'event: greeting\nid: 1\ndata: hello\n\ndata: {"n":2}\n\n'


def test_file_response(server):
    _, _, client = server
    r = client.get("/api/download")
    assert r.content == (Path(__file__).parent / "apps.py").read_bytes()
    assert r.headers["content-disposition"] == "attachment; filename*=utf-8''apps.py"


APPS_PY = (Path(__file__).parent / "apps.py").read_bytes()


@pytest.mark.parametrize("path", ["/api/file", "/api/file-chunked", "/api/file-rewrapped"])
def test_file_response_headers(server, path):
    backend, _, client = server
    # range and conditional headers get the whole file on every framework, without the extras a native file response adds
    r = client.get(path, headers={"range": "bytes=0-9", "if-modified-since": "Fri, 01 Jan 2100 00:00:00 GMT", "if-none-match": "*"})
    assert r.status_code == 200
    assert r.content == APPS_PY
    assert r.headers["content-type"] == "text/x-python"
    # a file larger than one chunk is streamed, and Robyn sends a stream chunked, without its content-length
    assert r.headers.get("content-length") == (None if backend.startswith("robyn") and path != "/api/file" else str(len(APPS_PY)))
    assert (r.headers["x-file"], r.headers["x-baseroute"]) == ("yes", "GET")
    assert r.headers.get_list("set-cookie") == ["seen=1; Path=/; SameSite=lax"]
    assert not {"etag", "last-modified", "accept-ranges", "content-range", "content-disposition"} & set(r.headers)


def _raw(port: int, request: bytes) -> bytes:
    with socket.create_connection(("127.0.0.1", port)) as sock:
        sock.sendall(request)
        data = b""
        while chunk := sock.recv(65536):
            data += chunk
    return data


@pytest.mark.parametrize("path", ["/api/file", "/api/file-chunked", "/api/file-rewrapped"])
def test_file_response_head(server, path):
    backend, port, _ = server
    head, _, body = _raw(port, f"HEAD {path} HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n".encode()).partition(b"\r\n\r\n")
    assert head.startswith(b"HTTP/1.1 200 ")
    if not (backend.startswith("robyn") and path != "/api/file"):
        assert f"content-length: {len(APPS_PY)}".encode() in head.lower()
    assert body == b""


def test_file_handle_closed_on_disconnect(server):
    _, port, client = server
    with httpx.Client(base_url=f"http://127.0.0.1:{port}") as other, other.stream("GET", "/api/big") as r:
        chunks = r.iter_raw()
        next(chunks)
        assert client.get("/api/big/open").json()["open"]
    _until(lambda: not client.get("/api/big/open").json()["open"])


def test_multipart_upload(server):
    backend, _, client = server
    r = client.post("/api/upload", data={"name": "report"}, files={"file": ("data.csv", b"a,b\n1,2\n", "text/csv")})
    if backend.startswith("robyn"):
        # robyn parses multipart itself: files are keyed by filename, without a content type
        assert r.json() == {"name": "report", "data.csv": ["data.csv", "application/octet-stream", 8]}
    else:
        assert r.json() == {"name": "report", "file": ["data.csv", "text/csv", 8]}


def test_urlencoded_form(server):
    _, _, client = server
    assert client.post("/api/upload", data={"a": "1", "b": "two words"}).json() == {"a": "1", "b": "two words"}


def test_form_limits(server):
    _, _, client = server
    limited = "/api/upload/limited"
    ok = client.post(limited, data={"a": "x" * 1024, "b": "2"}, files={"f": ("one.txt", b"x" * 4096)})
    assert ok.status_code == 200 and ok.json() == {"items": 3}
    for kwargs, detail in [
        ({"data": {"a": "1", "b": "2", "c": "3"}, "files": {"f": ("one.txt", b"1")}}, "Too many fields. Maximum number of fields is 2."),
        ({"files": [("f", ("one.txt", b"1")), ("g", ("two.txt", b"2"))]}, "Too many files. Maximum number of files is 1."),
        ({"data": {"a": "x" * 1025}, "files": {"f": ("one.txt", b"1")}}, "Part exceeded maximum size of 1KB."),
        ({"data": {"a": "1", "b": "2", "c": "3"}}, "Too many fields. Maximum number of fields is 2."),
        ({"data": {"a": "x" * 1023}}, "Field exceeded maximum size of 1KB."),
    ]:
        r = client.post(limited, **kwargs)
        assert (r.status_code, r.text) == (400, detail), kwargs
    # the defaults allow 1000 fields
    assert client.post("/api/upload", data={f"f{i}": "" for i in range(1000)}, files={"f": ("one.txt", b"1")}).status_code == 200
    r = client.post("/api/upload", data={f"f{i}": "" for i in range(1001)}, files={"f": ("one.txt", b"1")})
    assert (r.status_code, r.text) == (400, "Too many fields. Maximum number of fields is 1000.")


def test_streaming_request(server):
    _, _, client = server
    r = client.post("/api/count", content=iter([b"x" * 70000, b"y" * 30000]))
    assert r.json() == {"bytes": 100000}


def test_sync_handlers_do_not_block_each_other(server):
    _, _, client = server
    with ThreadPoolExecutor(2) as pool:
        blocking = pool.submit(client.get, "/api/blocking")
        unblock = pool.submit(client.get, "/api/unblock")
        assert unblock.result().json() == {"started": True}
        assert blocking.result().json() == {"released": True}


def test_sync_stream_iterators_do_not_block_each_other(server):
    _, _, client = server
    with ThreadPoolExecutor(2) as pool:
        blocking = pool.submit(client.get, "/api/stream-blocking")
        unblock = pool.submit(client.get, "/api/stream-unblock")
        assert unblock.result().text == "data: True\n\n"
        assert blocking.result().text == "True"


def test_sync_stream_iterator_closed_on_disconnect(server):
    backend, port, client = server
    if backend == "falcon-asgi":
        pytest.skip("Falcon ASGI only watches for disconnects on resp.sse, so a plain stream runs until it ends")
    with httpx.Client(base_url=f"http://127.0.0.1:{port}") as other, other.stream("GET", "/api/endless") as r:
        next(r.iter_raw())
    _until(lambda: client.get("/api/endless-closed").json()["closed"])


def test_sync_api_key_verify_does_not_block(server):
    _, _, client = server
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(client.get, "/api/verify", headers={"x-api-key": "first"})
        second = pool.submit(client.get, "/api/verify", headers={"x-api-key": "second"})
        assert second.result().json() == {"scheme": "apiKey"}
        assert first.result().json() == {"scheme": "apiKey"}


def test_request_body_reaches_handler_while_client_sends(server):
    backend, port, client = server
    seen_early = False

    def body():
        nonlocal seen_early
        # 64 KiB fills one read on WSGI servers, which read the body in 64 KiB blocks
        yield b"x" * 65536
        deadline = time.monotonic() + 1
        while not seen_early and time.monotonic() < deadline:
            seen_early = httpx.get(f"http://127.0.0.1:{port}/api/progress").json()["chunks"] > 0
        yield b"y" * 10

    chunks = client.post("/api/progress", content=body()).json()["chunks"]
    if backend.startswith("robyn"):
        # Robyn reads the whole body before calling Python
        assert not seen_early and chunks == 1
    else:
        assert seen_early and chunks >= 2


def _until(check) -> None:
    assert any(check() or time.sleep(0.02) for _ in range(100))


def test_client_leaving_mid_upload_ends_handler(server):
    backend, port, client = server
    if backend.startswith("robyn"):
        pytest.skip("Robyn calls the handler only after the whole body has arrived")
    with socket.create_connection(("127.0.0.1", port)) as sock:
        sock.sendall(b"POST /api/progress HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: 100000\r\n\r\n" + b"x" * 65536)
        _until(lambda: client.get("/api/progress").json()["active"])
    _until(lambda: not client.get("/api/progress").json()["active"])


def test_cors_preflight(server):
    _, _, client = server
    headers = {"origin": "https://app.example", "access-control-request-method": "PUT", "access-control-request-headers": "x-token"}
    r = client.options("/cors/data", headers=headers)
    assert r.status_code == 200
    assert r.headers["access-control-allow-origin"] == "https://app.example"
    assert r.headers["access-control-allow-methods"] == "GET, PUT"
    assert r.headers["access-control-allow-headers"] == "x-token"
    denied = client.options("/cors/data", headers={**headers, "origin": "https://evil.example"})
    assert denied.status_code == 400


def test_cors_actual_request(server):
    _, _, client = server
    r = client.get("/cors/data", headers={"origin": "https://app.example"})
    assert r.json() == {"ok": True}
    assert r.headers["access-control-allow-origin"] == "https://app.example"
    assert "access-control-allow-origin" not in client.get("/cors/data", headers={"origin": "https://evil.example"}).headers


def test_identity_from_middleware(server):
    _, _, client = server
    assert client.get("/secure/me").status_code == 401
    assert client.get("/secure/me", headers={"authorization": "secret"}).json() == {"subject": "alice", "scopes": ["read"]}


def _skip_without_websockets(backend):
    if backend in ("falcon", "wsgi"):
        pytest.skip("WSGI has no websockets")


def test_websocket_echo(server):
    backend, port, _ = server
    _skip_without_websockets(backend)
    with ws_client.connect(f"ws://127.0.0.1:{port}/ws/echo") as ws:
        ws.send("hello")
        assert ws.recv() == "hello"
        ws.send(b"\x00\x01")
        assert ws.recv() == b"\x00\x01"


def test_websocket_json_and_query(server):
    backend, port, _ = server
    _skip_without_websockets(backend)
    with ws_client.connect(f"ws://127.0.0.1:{port}/ws/json?name=bob") as ws:
        ws.send(json.dumps([1, 2]))
        assert json.loads(ws.recv()) == {"name": "bob", "data": [1, 2]}


def test_websocket_context_does_not_leak_between_connections(server):
    backend, port, _ = server
    _skip_without_websockets(backend)
    for _ in range(3):
        with ws_client.connect(f"ws://127.0.0.1:{port}/ws/context") as ws:
            assert ws.recv(timeout=5) == "None"


def test_websocket_exception_closes_with_code(server):
    backend, port, _ = server
    _skip_without_websockets(backend)
    if backend.startswith("robyn"):
        pytest.skip("robyn cannot send a close code")
    with ws_client.connect(f"ws://127.0.0.1:{port}/ws/reject") as ws, pytest.raises(ws_exceptions.ConnectionClosed) as info:
        ws.recv(timeout=5)
    close = info.value.rcvd
    assert close is not None and (close.code, close.reason) == (4001, "go away")


def test_websocket_middleware(server):
    backend, port, _ = server
    _skip_without_websockets(backend)
    with ws_client.connect(f"ws://127.0.0.1:{port}/secure/ws?token=secret") as ws:
        assert ws.recv(timeout=5) == "hello alice"
    received = []
    with pytest.raises((ws_exceptions.InvalidStatus, ws_exceptions.ConnectionClosed)), ws_client.connect(f"ws://127.0.0.1:{port}/secure/ws") as ws:
        while True:
            received.append(ws.recv(timeout=5))
    assert "hello alice" not in received


ASGI_BACKENDS = ("fastapi", "starlette", "quart", "falcon-asgi", "litestar", "asgi")
# frameworks with a websocket object of their own, which a handler can accept itself
NATIVE_WEBSOCKET_BACKENDS = ("fastapi", "starlette", "quart", "falcon-asgi", "litestar")


def test_websocket_accepted_by_handler(server):
    backend, port, _ = server
    _skip_without_websockets(backend)
    with ws_client.connect(f"ws://127.0.0.1:{port}/ws/deferred") as ws:
        assert ws.recv(timeout=5) == "accepted"
    with ws_client.connect(f"ws://127.0.0.1:{port}/secure/deferred?token=secret") as ws:
        assert ws.recv(timeout=5) == "hello alice"
    for path in ("/ws/deferred?refuse=true", "/secure/deferred"):
        if backend in ASGI_BACKENDS:
            # refused before the handshake completes
            with pytest.raises(ws_exceptions.InvalidStatus):
                ws_client.connect(f"ws://127.0.0.1:{port}{path}")
        else:
            # tornado and robyn accept before the handler runs, and aiohttp accepts to send the close code
            received = []
            with pytest.raises(ws_exceptions.ConnectionClosed), ws_client.connect(f"ws://127.0.0.1:{port}{path}") as ws:
                while True:
                    received.append(ws.recv(timeout=5))
            assert not {"accepted", "hello alice"} & set(received)


def test_websocket_accepted_natively(server):
    backend, port, _ = server
    if backend not in NATIVE_WEBSOCKET_BACKENDS:
        pytest.skip("the handler accepts on the framework's own websocket, as the ASGI frameworks offer it")
    for _ in range(2):
        with ws_client.connect(f"ws://127.0.0.1:{port}/ws/native") as ws:
            assert ws.recv(timeout=5) == "native"
            with pytest.raises(ws_exceptions.ConnectionClosedOK):
                ws.recv(timeout=5)


def test_websocket_send_after_client_left(server):
    backend, port, client = server
    _skip_without_websockets(backend)
    if backend.startswith("robyn"):
        pytest.skip("robyn drops sends to a closed connection, and cancels the handler five seconds after the client leaves")
    with ws_client.connect(f"ws://127.0.0.1:{port}/ws/send-until-closed") as ws:
        assert ws.recv(timeout=5) == "ready"
    _until(lambda: client.get("/ws/send-until-closed/error").json()["error"] is not None)
    error = client.get("/ws/send-until-closed/error").json()["error"]
    # quart cancels the handler when it sees the client leave, which can come before the failed send
    expected = {"baseroute.exceptions.WebSocketDisconnect"} | ({"asyncio.exceptions.CancelledError"} if backend == "quart" else set())
    assert error in expected


def test_quart_send_to_a_client_that_left():
    pytest.importorskip("quart")
    from baseroute.backends.quart import QuartWebSocket
    from baseroute.exceptions import WebSocketDisconnect

    class Native:
        async def _close(self, code, reason):
            pass

        async def send(self, data):
            # what uvicorn raises, and quart before 0.23 lets through
            raise OSError("client disconnected")

    ws = QuartWebSocket("ws://testserver/ws", native=Native())
    with pytest.raises(WebSocketDisconnect) as e:
        asyncio.run(ws.send_text("tick"))
    assert e.value.code == 1006


def _skip_without_mounts(backend):
    if backend not in ASGI_BACKENDS:
        pytest.skip("mounted ASGI apps need an ASGI framework")


def test_mount_behind_middleware(server):
    backend, _, client = server
    _skip_without_mounts(backend)
    assert client.get("/mounted/app/x").status_code == 401
    secret = {"authorization": "secret"}
    r = client.post("/mounted/app/x/y?q=1", content=b"payload", headers=secret)
    assert r.status_code == 200
    assert r.json() == {"root_path": "/mounted/app", "path": "/mounted/app/x/y", "method": "POST", "body": "payload"}
    # middleware can change the status and headers of the app's response
    assert (r.headers["x-app"], r.headers["x-mounted"]) == ("foreign", "foreign")
    assert client.head("/mounted/app/x", headers=secret).status_code == 200
    # the mount takes only the paths under it
    assert client.get("/mounted/apps", headers=secret).status_code == 404
    # middleware that read the body hands it on, and middleware can answer in place of the app
    assert client.post("/mounted/read/x", content=b"again", headers=secret).json()["body"] == "again"
    assert client.get("/mounted/replaced/x", headers=secret).json() == {"replaced": True}
    assert client.get("/mounted/replaced/x", headers=secret).headers["x-mounted"] == "baseroute"


def test_mount_streams_without_buffering(server):
    backend, _, client = server
    _skip_without_mounts(backend)
    secret = {"authorization": "secret"}
    with client.stream("GET", "/mounted/app/stream", headers=secret) as r:
        chunks = r.iter_bytes()
        # the first chunk arrives while the app is still waiting to send the second
        assert next(chunks) == b"first;"
        assert client.get("/mounted/app/release", headers=secret).status_code == 200
        assert b"".join(chunks) == b"second"


def test_mount_websocket_behind_middleware(server):
    backend, port, _ = server
    _skip_without_mounts(backend)
    with ws_client.connect(f"ws://127.0.0.1:{port}/mounted/app/ws?token=secret") as ws:
        assert json.loads(ws.recv(timeout=5)) == {"root_path": "/mounted/app", "path": "/mounted/app/ws"}
    with pytest.raises(ws_exceptions.InvalidStatus):
        ws_client.connect(f"ws://127.0.0.1:{port}/mounted/app/ws")


def test_typed_body_and_response(server):
    _, _, client = server
    created = client.post("/typed/widgets", json={"name": "a", "size": 2}, headers={"x-request-id": "r1"})
    assert created.status_code == 201
    assert created.json() == {"name": "a", "size": 2, "id": 1}
    invalid = client.post("/typed/widgets", json={"name": "a", "size": 0})
    assert invalid.status_code == 422
    assert [e["loc"] for e in invalid.json()["detail"]] == [["body", "size"]]
    assert client.get("/typed/widgets/7", params={"size": "5"}).json() == {"name": "w", "size": 5, "id": 7}


def test_route_without_middleware(server):
    _, _, client = server
    # GET and DELETE share the path; HEAD uses GET's handler
    r = client.get("/typed/widgets/7")
    assert (r.status_code, r.headers["content-type"], r.content) == (200, "application/json", b'{"name":"w","size":3,"id":7}')
    head = client.head("/typed/widgets/7")
    assert (head.status_code, head.headers["content-type"], head.content) == (200, "application/json", b"")
    assert client.delete("/typed/widgets/7").json() == {"deleted": 7}
    missing = client.delete("/typed/widgets/0")
    assert (missing.status_code, missing.text) == (404, "no such widget")
    assert client.get("/typed/widgets/x").status_code == 404
    assert [e["loc"] for e in client.get("/typed/widgets/7", params={"size": "x"}).json()["detail"]] == [["query", "size"]]


def test_openapi_document(server):
    backend, _, client = server
    # litestar serves its own document and docs pages under /schema
    document = client.get("/schema/openapi.json" if backend == "litestar" else "/openapi.json").json()
    assert document["paths"]["/typed/widgets/{widget_id}"]["get"]["responses"]["200"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/Widget"
    }
    assert {"NewWidget", "Widget"} <= set(document["components"]["schemas"])
    assert "/openapi.json" not in document["paths"]
    assert not [path for path in document["paths"] if path.startswith("/mounted")]
    docs = client.get("/schema/swagger" if backend == "litestar" else "/docs")
    assert docs.status_code == 200
    assert "swagger" in docs.text.lower()


def _token(client, sub="alice", scope="read", expires_in=300) -> str:
    return client.get("/idp/token", params={"sub": sub, "scope": scope, "expires_in": expires_in}).json()["access_token"]


def test_oauth_bearer_jwt(server):
    _, _, client = server
    token = _token(client)
    for _ in range(2):
        me = client.get("/oauth/me", headers={"authorization": f"Bearer {token}"})
        assert me.status_code == 200
        assert me.json() == {"subject": "alice", "scopes": ["read"], "scheme": "bearer"}
    missing = client.get("/oauth/me")
    assert (missing.status_code, missing.headers["www-authenticate"]) == (401, "Bearer")
    invalid = client.get("/oauth/me", headers={"authorization": "Bearer not-a-jwt"})
    assert invalid.status_code == 401
    assert invalid.headers["www-authenticate"].startswith('Bearer error="invalid_token"')
    expired = client.get("/oauth/me", headers={"authorization": f"Bearer {_token(client, expires_in=-600)}"})
    assert expired.status_code == 401


def test_oauth_scopes(server):
    _, _, client = server
    forbidden = client.get("/oauth/admin", headers={"authorization": f"Bearer {_token(client)}"})
    assert forbidden.status_code == 403
    assert forbidden.headers["www-authenticate"] == 'Bearer error="insufficient_scope", scope="admin"'
    allowed = client.get("/oauth/admin", headers={"authorization": f"Bearer {_token(client, scope='read admin')}"})
    assert allowed.status_code == 200


def test_oauth_introspection(server):
    _, _, client = server
    me = client.get("/opaque/me", headers={"authorization": "Bearer opaque-bob"})
    assert me.json() == {"subject": "bob", "scopes": ["read"], "scheme": "bearer"}
    assert client.get("/opaque/me", headers={"authorization": "Bearer opaque-bob"}).status_code == 200
    assert client.get("/opaque/me", headers={"authorization": "Bearer revoked"}).status_code == 401


def test_api_key_sources(server):
    _, _, client = server
    expected = {"subject": "service", "scopes": [], "scheme": "apiKey"}
    assert client.get("/keys/me", headers={"x-api-key": "key-1"}).json() == expected
    assert client.get("/keys/me", headers={"authorization": "ApiKey key-1"}).json() == expected
    assert client.get("/keys/me", params={"api_key": "key-1"}).json() == expected
    assert client.get("/keys/me", cookies={"api_key": "key-1"}).json() == expected
    assert client.get("/keys/me").status_code == 401
    wrong = client.get("/keys/me", headers={"x-api-key": "key-2"})
    assert (wrong.status_code, wrong.headers["www-authenticate"]) == (401, "ApiKey")


def test_basic_auth(server):
    _, _, client = server
    assert client.get("/basic/me", auth=("alice", "pässword")).json() == {"subject": "alice", "scopes": [], "scheme": "basic"}
    for auth in (None, ("alice", "wrong")):
        refused = client.get("/basic/me", auth=auth)
        assert (refused.status_code, refused.headers["www-authenticate"]) == (401, 'Basic realm="baseroute", charset="UTF-8"')


def test_background_tasks(server, caplog):
    _, _, client = server
    assert client.post("/background/a").json() == {"queued": "a"}
    # a failing task is logged and the next one still runs
    _until(lambda: client.get("/background/a").json() == ["sync", "async"])
    assert client.delete("/background/b").status_code == 204
    _until(lambda: client.get("/background/b").json() == ["deleted"])
    assert client.put("/background/c").text == "put"
    _until(lambda: client.get("/background/c").json() == ["response"])


def test_max_body_size(server):
    _, _, client = server
    assert client.post("/limited/body", content=b"x" * 1000).json() == {"size": 1000}
    too_large = client.post("/limited/body", content=b"x" * 1001)
    assert (too_large.status_code, too_large.text) == (413, "request body is larger than 1000 bytes")
    # without a content-length, the body is counted as it arrives
    assert client.post("/limited/body", content=iter([b"x" * 600, b"x" * 600])).status_code == 413
    assert client.post("/limited/form", files={"upload": ("a.txt", b"x" * 100)}).status_code == 200
    assert client.post("/limited/form", files={"upload": ("a.txt", b"x" * 2000)}).status_code == 413


def test_session_store(server):
    _, _, client = server
    client.cookies.delete("sid")
    assert client.post("/stored-session/visit").json() == {"visits": 1}
    assert client.post("/stored-session/visit").json() == {"visits": 2}
    # the cookie holds a signed id, not the data
    assert client.cookies["sid"].count(".") == 1 and "visits" not in client.cookies["sid"]
    assert client.delete("/stored-session/visit").status_code == 204
    assert "sid" not in client.cookies
    assert client.post("/stored-session/visit").json() == {"visits": 1}
    client.cookies.delete("sid")


def test_exception_handlers(server):
    _, _, client = server
    teapot = client.get("/handled/teapot")
    assert (teapot.status_code, teapot.json()) == (418, {"teapot": "/handled/teapot"})
    # an Unauthorized raised for a missing identity goes to the 401 handler
    login = client.get("/handled/login-required", follow_redirects=False)
    assert (login.status_code, login.headers["location"]) == (303, "/login?next=/handled/login-required")
    assert client.get("/handled/login-required", headers={"x-api-key": "key-1"}).json() == {"subject": "service"}
    # a route without middleware takes each framework's direct path
    direct = client.get("/handled-direct/teapot")
    assert (direct.status_code, direct.text) == (418, "short and stout")


def test_url_for(server):
    _, port, client = server
    links = client.get("/links/a%20b/c/d.txt").json()
    assert links == {"path": "/links/a%20b/c/d.txt", "url": f"http://127.0.0.1:{port}/links/a%20b/c/d.txt"}


def test_auth_websockets(server):
    backend, port, client = server
    _skip_without_websockets(backend)
    token = _token(client)
    with ws_client.connect(f"ws://127.0.0.1:{port}/oauth/ws?access_token={token}") as ws:
        assert ws.recv(timeout=5) == "hello alice"
    with ws_client.connect(f"ws://127.0.0.1:{port}/keys/ws?api_key=key-1") as ws:
        assert ws.recv(timeout=5) == "hello service"


def test_oauth_login(server):
    _, port, _ = server
    with httpx.Client(base_url=f"http://127.0.0.1:{port}") as browser:
        assert browser.get("/members/me").status_code == 401
        page = browser.get("/members/me?x=1", headers={"accept": "text/html"})
        assert (page.status_code, page.headers["location"]) == (303, "/auth/login?next=%2Fmembers%2Fme%3Fx%3D1")
        to_provider = browser.get(page.headers["location"])
        assert to_provider.status_code == 303
        assert to_provider.headers["location"].startswith(f"http://127.0.0.1:{port}/idp/authorize?")
        to_callback = browser.get(to_provider.headers["location"])
        done = browser.get(to_callback.headers["location"])
        assert (done.status_code, done.headers["location"]) == (303, "/members/me?x=1")
        me = browser.get("/members/me")
        assert me.json() == {"subject": "alice", "scopes": ["email", "openid", "profile"], "scheme": "session"}
        token = browser.get("/members/token").json()["token"]
        assert browser.get("/oauth/me", headers={"authorization": f"Bearer {token}"}).json()["subject"] == "alice"
        assert browser.get("/auth/logout").headers["location"] == "/"
        assert browser.get("/members/me").status_code == 401


def test_root_path(proxied):
    backend, port, client = proxied
    who = client.get("/api/whoami").json()
    assert (who["path"], who["root_path"]) == ("/proxy/api/whoami", "/proxy")
    assert client.get("/api/inspect").json()["url"] == f"http://127.0.0.1:{port}/proxy/api/inspect"
    assert client.get("/links/a/b").json()["url"] == f"http://127.0.0.1:{port}/proxy/links/a/b"
    if backend not in ("falcon", "wsgi"):
        with ws_client.connect(f"ws://127.0.0.1:{port}/ws/where") as ws:
            assert json.loads(ws.recv(timeout=5)) == {"path": "/proxy/ws/where", "root_path": "/proxy"}


def test_docs_behind_a_proxy(proxied):
    backend, _, client = proxied
    if backend == "litestar":
        pytest.skip("litestar serves its own docs")
    assert client.get("/openapi.json").json()["servers"] == [{"url": "/proxy"}]
    assert "/proxy/openapi.json" in client.get("/docs").text
    assert "/proxy/openapi.json" in client.get("/redoc").text


def test_oauth_login_behind_a_proxy(proxied):
    _, port, _ = proxied
    origin = f"http://127.0.0.1:{port}"

    def via_proxy(location: str) -> str:
        # the proxy serves the app under /proxy and strips that prefix
        return location.removeprefix(origin).removeprefix("/proxy")

    with httpx.Client(base_url=origin) as browser:
        page = browser.get("/members/me?x=1", headers={"accept": "text/html"})
        assert (page.status_code, page.headers["location"]) == (303, "/proxy/auth/login?next=%2Fproxy%2Fmembers%2Fme%3Fx%3D1")
        to_provider = browser.get(via_proxy(page.headers["location"]))
        assert parse_qs(urlparse(to_provider.headers["location"]).query)["redirect_uri"] == [f"{origin}/proxy/auth/callback"]
        to_callback = browser.get(to_provider.headers["location"])
        assert to_callback.headers["location"].startswith(f"{origin}/proxy/auth/callback?")
        done = browser.get(via_proxy(to_callback.headers["location"]))
        assert (done.status_code, done.headers["location"]) == (303, "/proxy/members/me?x=1")
        assert browser.get("/members/me").json()["subject"] == "alice"
        assert browser.get("/auth/logout").headers["location"] == "/proxy/"
        assert browser.get("/members/me").status_code == 401


def test_oauth_login_rejects_forged_state(server):
    _, port, _ = server
    with httpx.Client(base_url=f"http://127.0.0.1:{port}") as browser:
        to_provider = browser.get("/auth/login")
        to_callback = browser.get(to_provider.headers["location"])
        forged = to_callback.headers["location"].replace("state=", "state=x")
        assert browser.get(forged).status_code == 400
        # the login attempt is used up, so even the real callback now fails
        assert browser.get(to_callback.headers["location"]).status_code == 400


def test_aiohttp_send_after_disconnect():
    pytest.importorskip("aiohttp")
    from baseroute.backends.aiohttp import AiohttpWebSocket
    from baseroute.exceptions import WebSocketDisconnect

    class Closed:
        close_code = None

        async def send_str(self, data):
            raise ConnectionResetError

    ws = AiohttpWebSocket.__new__(AiohttpWebSocket)
    ws.native = Closed()
    with pytest.raises(WebSocketDisconnect) as excinfo:
        asyncio.run(ws._send("hi"))
    assert excinfo.value.code == 1000


@pytest.mark.parametrize("method", ["GET", "HEAD"])
@pytest.mark.parametrize("backend", ["fastapi", "starlette", "litestar"])
def test_asgi_pathsend(backend, method):
    """uvicorn does not offer `http.response.pathsend`, so call the app directly as a server that does."""
    pytest.importorskip(REQUIRES[backend])
    from apps import HERE, make_app

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": "/api/file",
        "raw_path": b"/api/file",
        "query_string": b"",
        "root_path": "",
        "headers": [(b"host", b"testserver")],
        "client": ("127.0.0.1", 1),
        "server": ("testserver", 80),
        "extensions": {"http.response.pathsend": {}},
    }
    sent = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    asyncio.run(make_app(backend)(scope, receive, send))
    start, end = sent
    assert start["status"] == 200
    assert start["headers"] == [
        (b"x-file", b"yes"),
        (b"content-type", b"text/x-python"),
        (b"content-length", str(len(APPS_PY)).encode()),
        (b"set-cookie", b"seen=1; Path=/; SameSite=lax"),
        (b"x-baseroute", method.encode()),
    ]
    if method == "HEAD":
        assert end == {"type": "http.response.body", "body": b""}
    else:
        assert end == {"type": "http.response.pathsend", "path": str(HERE.resolve())}


@pytest.mark.parametrize(
    ("path", "leaves", "expected"),
    [("/ws/native", False, ["websocket.accept", "websocket.send", "websocket.close"]), ("/ws/native-receive", True, ["websocket.accept"])],
)
@pytest.mark.parametrize("backend", NATIVE_WEBSOCKET_BACKENDS)
def test_websocket_closed_natively(backend, path, leaves, expected, caplog):
    """Servers refuse sends after a close, so call the app directly as a server that fails on them."""
    pytest.importorskip(REQUIRES[backend])
    from apps import make_app

    scope = {
        "type": "websocket",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "scheme": "ws",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [(b"host", b"testserver")],
        "client": ("127.0.0.1", 1),
        "server": ("testserver", 80),
        "subprotocols": [],
    }
    sent = []

    async def main():
        accepted, closed = asyncio.Event(), asyncio.Event()
        messages = iter([{"type": "websocket.connect"}] + [{"type": "websocket.disconnect", "code": 1000}] * leaves)

        async def receive():
            message = next(messages, None)
            if message is None:
                await closed.wait()
                message = {"type": "websocket.disconnect", "code": 1000}
            elif message["type"] == "websocket.disconnect":
                # the client leaves after the handshake; quart 0.22 reads ahead of the handler
                await accepted.wait()
                closed.set()
            return message

        async def send(message):
            if closed.is_set():
                raise RuntimeError(f"{message['type']} sent after websocket.close")
            sent.append(message["type"])
            if message["type"] == "websocket.accept":
                accepted.set()
            if message["type"] == "websocket.close":
                closed.set()

        await asyncio.wait_for(make_app(backend)(scope, receive, send), 5)

    asyncio.run(main())
    assert sent == expected
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


def test_aiohttp_file_without_sendfile():
    """uvloop has no `loop.sendfile`; the file is then written in chunks."""
    pytest.importorskip("aiohttp")
    from aiohttp import web

    from baseroute import FileResponse, Router

    router = Router()
    router.get("/file")(lambda: FileResponse(Path(__file__).parent / "apps.py"))
    app = router.apply(web.Application())

    async def no_sendfile(*args, **kwargs):
        raise NotImplementedError

    async def main():
        asyncio.get_running_loop().sendfile = no_sendfile
        runner = web.AppRunner(app)
        await runner.setup()
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        try:
            async with httpx.AsyncClient() as client:
                return (await client.get(f"http://127.0.0.1:{runner.addresses[0][1]}/file")).content
        finally:
            await runner.cleanup()

    assert asyncio.run(main()) == APPS_PY


@pytest.mark.parametrize("size", [0, 3, 4, 9])
def test_file_response_chunks(tmp_path, size):
    from baseroute import FileResponse, Response

    class SmallChunks(FileResponse):
        chunk_size = 4

    data = bytes(range(size))
    (tmp_path / "data").write_bytes(data)
    response = SmallChunks(tmp_path / "data", headers={"x-file": "yes"})

    async def main():
        return [chunk async for chunk in response.body_iterator()], await response._in_memory()

    chunks, in_memory = asyncio.run(main())
    assert chunks == [data[i : i + 4] for i in range(0, size, 4)]
    if size <= 4:
        assert type(in_memory) is Response
        assert (in_memory.body, in_memory.status, in_memory.headers.multi_items()) == (
            data,
            200,
            [("x-file", "yes"), ("content-type", "application/octet-stream")],
        )
    else:
        assert in_memory is response


def test_file_chunks_closed_before_read(tmp_path):
    from baseroute.responses import _FileChunks

    (tmp_path / "data").write_bytes(b"data")
    chunks = _FileChunks(str(tmp_path / "data"), 4)
    # a read still waiting for its thread when the response stopped does not open the file
    chunks.close()
    assert (chunks.read(), chunks.file) == (b"", None)


def test_aiohttp_file_after_disconnect():
    pytest.importorskip("aiohttp")
    from types import SimpleNamespace

    from baseroute import FileResponse
    from baseroute.backends.aiohttp import _send_file

    with pytest.raises(ConnectionResetError):
        gone = SimpleNamespace(transport=None)
        asyncio.run(_send_file(gone, None, FileResponse(Path(__file__).parent / "apps.py")))  # ty: ignore[invalid-argument-type]
