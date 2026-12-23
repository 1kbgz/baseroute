"""The framework-free ASGI and WSGI apps, called in process. test_backends.py runs the shared live tests on them under real servers."""

import asyncio
import io

import pytest

from baseroute import BackgroundTasks, FileResponse, Request, Router, StreamingResponse, WebSocket, WebSocketDisconnect, asgi, wsgi
from baseroute.backends.plain_wsgi import PlainWSGIRequest, _host, _input, _status

TestClient = pytest.importorskip("starlette.testclient").TestClient
werkzeug_test = pytest.importorskip("werkzeug.test")


def _router(done: list) -> Router:
    router = Router()

    @router.get("/items/{id:int}")
    def item(id: int):
        return {"id": id}

    @router.post("/items")
    def create():
        return {"created": True}

    @router.get("/text")
    def text():
        return "hello"

    @router.get("/stream")
    def stream():
        def chunks():
            try:
                yield b"a"
                yield b"b"
            finally:
                done.append("stream closed")

        return StreamingResponse(chunks())

    @router.get("/file")
    def file():
        return FileResponse(__file__)

    @router.get("/later")
    def later(tasks: BackgroundTasks):
        tasks.add_task(done.append, "background")
        return {"ok": True}

    @router.get("/teapot")
    def teapot():
        return "", 599

    return router


def test_asgi_routes_methods_and_heads():
    done = []
    client = TestClient(asgi(_router(done)))
    assert client.get("/items/3").json() == {"id": 3}
    assert client.get("/items/x").status_code == 404
    assert client.get("/missing").status_code == 404
    refused = client.delete("/items")
    assert (refused.status_code, refused.headers["allow"]) == (405, "POST")
    head = client.head("/items/3")
    assert (head.status_code, head.content, head.headers["content-length"]) == (200, b"", "8")
    assert client.head("/stream").content == b""
    assert client.get("/text").text == "hello"
    assert client.get("/file").content.startswith(b'"""The framework-free')
    assert client.get("/later").json() == {"ok": True}
    assert "background" in done


def test_asgi_sends_files_with_pathsend():
    app = asgi(_router([]))
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/file",
        "root_path": "",
        "query_string": b"",
        "headers": [],
        "extensions": {"http.response.pathsend": {}},
    }
    sent = []

    async def receive():
        return {"type": "http.request", "body": b""}

    async def send(message):
        sent.append(message)

    asyncio.run(app(scope, receive, send))
    assert sent[1] == {"type": "http.response.pathsend", "path": __file__}


def test_asgi_lifespan_and_unknown_websocket():
    app = asgi(_router([]))
    messages = iter([{"type": "lifespan.startup"}, {"type": "lifespan.shutdown"}])
    sent = []

    async def receive():
        return next(messages)

    async def send(message):
        sent.append(message["type"])

    asyncio.run(app({"type": "lifespan"}, receive, send))
    assert sent == ["lifespan.startup.complete", "lifespan.shutdown.complete"]
    sent.clear()
    asyncio.run(app({"type": "websocket", "path": "/nowhere", "headers": []}, receive, send))
    assert sent == ["websocket.close"]


def test_asgi_routes_below_the_root_path():
    router = Router()

    @router.get("/")
    def index(request: Request):
        return {"root_path": request.root_path}

    client = TestClient(asgi(router), root_path="/proxy")
    assert client.get("/proxy").json() == {"root_path": "/proxy"}
    assert client.get("/proxy/").json() == {"root_path": "/proxy"}


def test_asgi_websocket_after_the_client_left():
    router = Router()
    errors = []

    @router.websocket("/ws")
    async def ws(ws: WebSocket):
        try:
            await ws.send_text("x")
        except WebSocketDisconnect as e:
            errors.append(type(e).__name__)

    app = asgi(router)
    scope = {"type": "websocket", "path": "/ws", "root_path": "", "query_string": b"", "headers": [(b"host", b"x")], "scheme": "ws"}

    async def receive():
        return {"type": "websocket.connect"}

    async def send(message):
        if message["type"] == "websocket.send":
            raise OSError("client disconnected")

    asyncio.run(app(scope, receive, send))
    assert errors == ["WebSocketDisconnect"]


def test_wsgi_routes_methods_heads_and_bodies():
    done = []
    client = werkzeug_test.Client(wsgi(_router(done)))
    assert client.get("/items/3").json == {"id": 3}
    assert client.get("/items/x").status_code == 404
    refused = client.delete("/items")
    assert (refused.status_code, refused.headers["allow"]) == (405, "POST")
    head = client.head("/items/3")
    assert (head.status_code, head.data, head.headers["content-length"]) == (200, b"", "8")
    assert client.get("/stream").data == b"ab"
    done.clear()
    assert client.head("/stream").data == b""
    assert done == ["stream closed"]
    assert client.head("/text").data == b""
    assert client.head("/file").data == b""
    assert client.get("/file").data.startswith(b'"""The framework-free')
    # buffered, the client closes the body, which runs the background tasks
    assert client.get("/later", buffered=True).json == {"ok": True}
    assert "background" in done
    assert client.get("/teapot").status_code == 599


def test_wsgi_files_with_and_without_a_file_wrapper():
    app = wsgi(_router([]))
    environ = werkzeug_test.EnvironBuilder("/file").get_environ()
    environ.pop("wsgi.file_wrapper", None)
    body = app(environ, lambda status, headers: None)
    assert b"".join(body).startswith(b'"""The framework-free')
    body.close()
    wrapped = []
    environ["wsgi.file_wrapper"] = lambda file, size: wrapped.append((file.name, size)) or [b"sent by the server"]
    assert app(environ, lambda status, headers: None) == [b"sent by the server"]
    assert wrapped == [(__file__, FileResponse.chunk_size)]


def test_wsgi_refuses_websockets_and_mounts():
    router = Router()

    @router.websocket("/ws")
    async def ws(ws: WebSocket):
        pass

    with pytest.raises(TypeError, match="no websockets"):
        wsgi(router)
    router = Router()
    router.mount("/sub", TestClient)
    with pytest.raises(TypeError, match="mounts"):
        wsgi(router)


def test_wsgi_request_reads_the_environ():
    environ = werkzeug_test.EnvironBuilder(
        "/a b",
        "http://example.com/root",
        query_string="q=1",
        headers=[("x-k", "v")],
        environ_overrides={"REMOTE_ADDR": "1.2.3.4", "REMOTE_PORT": "5"},
    ).get_environ()
    environ["QUERY_STRING"] = "q=\xc3\xa9"
    request = PlainWSGIRequest(environ, {})
    assert request.query["q"] == "é"
    assert str(request.url) == "http://example.com/root/a%20b?q=%C3%A9"
    request = PlainWSGIRequest(environ, {})
    assert str(request.url) == "http://example.com/root/a%20b?q=%C3%A9"
    assert request.query["q"] == "é"
    assert request.headers["x-k"] == "v"
    assert request.client is not None
    assert (request.client.host, request.client.port) == ("1.2.3.4", 5)
    assert request.root_path == "/root"
    del environ["REMOTE_ADDR"]
    assert PlainWSGIRequest(environ, {}).client is None
    environ["REMOTE_ADDR"] = "1.2.3.4"
    del environ["REMOTE_PORT"]
    assert PlainWSGIRequest(environ, {}).client == ("1.2.3.4", None)


def test_wsgi_host_and_status():
    assert _host({"HTTP_HOST": "h:1"}) == "h:1"
    assert _host({"SERVER_NAME": "s", "SERVER_PORT": "80", "wsgi.url_scheme": "http"}) == "s"
    assert _host({"SERVER_NAME": "s", "SERVER_PORT": "443", "wsgi.url_scheme": "https"}) == "s"
    assert _host({"SERVER_NAME": "s", "SERVER_PORT": "8080"}) == "s:8080"
    assert _status(404) == "404 Not Found"
    assert _status(599) == "599 "


def test_wsgi_input_reads_only_the_body():
    stream = io.BytesIO(b"bodyand more")
    bounded = _input({"CONTENT_LENGTH": "4", "wsgi.input": stream})
    assert (bounded.read(2), bounded.read(), bounded.read()) == (b"bo", b"dy", b"")
    chunked = io.BytesIO(b"chunked")
    assert _input({"wsgi.input": chunked, "wsgi.input_terminated": True}) is chunked
    assert _input({"wsgi.input": io.BytesIO(b"unknown length")}).read() == b""
