import asyncio

import pytest

from baseroute import HTTPException, Router, StreamingResponse, Unauthorized, WebSocketException
from baseroute.backends._asgi import dispatch_mounts, mounted


def scope(path="/m/x", method="GET", type="http", **extra):
    return {"type": type, "method": method, "path": path, "root_path": "", "query_string": b"", "headers": [(b"host", b"testserver")], **extra}


def run(app, scope, body=b"") -> list:
    sent = []
    messages = [{"type": "http.request", "body": body, "more_body": False}] if scope["type"] == "http" else [{"type": "websocket.connect"}]

    async def receive():
        return messages.pop(0) if messages else {"type": "http.disconnect"}

    async def send(message):
        sent.append(message)

    asyncio.run(app(scope, receive, send))
    return sent


def mount_app(app, *middleware, path="/m"):
    router = Router()
    router.mount(path, app, middleware=middleware)
    (mount,) = router.compile_mounts()
    return mounted(mount)


async def hello(scope, receive, send):
    await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"text/plain")]})
    await send({"type": "http.response.body", "body": b"hello"})


def test_mount_paths():
    async def mw(request, call_next):
        return await call_next(request)

    outer, inner = Router(prefix="/a", middleware=[mw]), Router()
    inner.mount("/static/", hello)
    outer.include(inner, prefix="/b")
    files = Router(prefix="/files")
    files.mount("/", hello)
    outer.include(files)
    assert [(m.path, len(m.middleware)) for m in outer.compile_mounts()] == [("/a/b/static", 1), ("/a/files", 1)]
    assert outer.compile() == ([], [])
    with pytest.raises(ValueError, match="parameters"):
        Router().mount("/{name}", hello)
    root = Router()
    root.mount("/", hello)
    with pytest.raises(ValueError, match="at /"):
        root.compile_mounts()
    twice = Router()
    twice.mount("/m", hello)
    twice.mount("/m/", hello)
    with pytest.raises(ValueError, match="duplicate mount /m"):
        twice.compile_mounts()


@pytest.mark.parametrize("framework", ["flask", "tornado", "falcon"])
def test_mounts_need_an_asgi_framework(framework):
    if framework == "flask":
        app = pytest.importorskip("flask").Flask(__name__)
    elif framework == "tornado":
        app = pytest.importorskip("tornado.web").Application()
    else:
        app = pytest.importorskip("falcon").App()
    router = Router()
    router.mount("/m", hello)
    with pytest.raises(TypeError, match="ASGI"):
        router.apply(app)


def test_dispatch_mounts_scope():
    seen = []

    async def record(scope, receive, send):
        seen.append((scope.get("root_path"), scope["path"], scope.get("app_root_path")))

    router = Router()
    router.mount("/m", record)
    dispatch = dispatch_mounts(router.compile_mounts(), record)
    run(dispatch, scope("/proxy/m/x", root_path="/proxy"))
    run(dispatch, scope("/m/x"))
    # not under the mount: the framework's own app
    run(dispatch, scope("/m"))
    run(dispatch, scope("/mx/y"))
    run(dispatch, {"type": "lifespan", "path": "/m/x"})
    assert seen == [("/proxy/m", "/proxy/m/x", "/proxy"), ("/m", "/m/x", ""), ("", "/m", None), ("", "/mx/y", None), (None, "/m/x", None)]


def test_mount_without_middleware_is_the_app():
    assert mount_app(hello) is hello


def test_middleware_sees_the_request():
    seen = {}

    async def look(request, call_next):
        seen.update(query=dict(request.query), url=str(request.url), client=request.client, header=request.headers.get("x-a"))
        return await call_next(request)

    s = scope("/m/a b", query_string=b"q=1", headers=[(b"x-a", b"1")], server=("example", 8000), client=("10.0.0.1", 5))
    assert run(mount_app(hello, look), s)[1]["body"] == b"hello"
    assert seen == {"query": {"q": "1"}, "url": "http://example:8000/m/a%20b?q=1", "client": ("10.0.0.1", 5), "header": "1"}
    run(mount_app(hello, look), scope(headers=[]))
    assert (seen["url"], seen["client"]) == ("http://localhost/m/x", None)


def test_middleware_replaces_the_response():
    cancelled = []

    async def slow(scope, receive, send):
        try:
            await send({"type": "http.response.start", "status": 200, "headers": []})
        except asyncio.CancelledError:
            cancelled.append(True)
            raise

    async def replace(request, call_next):
        response = await call_next(request)
        with pytest.raises(RuntimeError, match="straight to the client"):
            response.body  # noqa: B018
        assert repr(response) == "_Forwarded(200)"
        return {"replaced": True}

    sent = run(mount_app(slow, replace), scope())
    assert cancelled == [True]
    assert sent[0]["status"] == 200 and (b"content-length", b"17") in sent[0]["headers"]
    assert sent[1]["body"] == b'{"replaced":true}'


def test_middleware_refuses_with_a_stream():
    async def refuse(request, call_next):
        return StreamingResponse(iter([b"a", "b"]), 403)

    assert [m.get("body") for m in run(mount_app(hello, refuse), scope())] == [None, b"a", b"b", b""]
    assert [m.get("body") for m in run(mount_app(hello, refuse), scope(method="HEAD"))] == [None, b""]
    assert run(mount_app(hello, refuse), scope())[0]["status"] == 403

    async def empty(request, call_next):
        raise HTTPException(204, "")

    start, body = run(mount_app(hello, empty), scope(method="HEAD"))
    assert start["headers"] == [(b"content-type", b"text/plain; charset=utf-8")] and body["body"] == b""


def test_middleware_error_after_the_app_started():
    cancelled = []

    async def held(scope, receive, send):
        try:
            await send({"type": "http.response.start", "status": 200, "headers": []})
        except asyncio.CancelledError:
            cancelled.append(True)
            raise

    async def fail(request, call_next):
        await call_next(request)
        raise KeyError("after")

    with pytest.raises(KeyError):
        run(mount_app(held, fail), scope())
    assert cancelled == [True]


def test_app_without_a_response():
    async def nothing(scope, receive, send):
        pass

    async def broken(scope, receive, send):
        raise KeyError("broken")

    async def passthrough(request, call_next):
        return await call_next(request)

    with pytest.raises(RuntimeError, match="returned without a response"):
        run(mount_app(nothing, passthrough), scope())
    with pytest.raises(KeyError):
        run(mount_app(broken, passthrough), scope())


def test_body_read_by_middleware_is_sent_again():
    async def echo(scope, receive, send):
        message = await receive()
        assert await receive() == {"type": "http.disconnect"}
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": message["body"]})

    async def read(request, call_next):
        assert await request.body() == b"data"
        return await call_next(request)

    async def stream(request, call_next):
        assert [chunk async for chunk in request.stream()] == [b"data"]
        return await call_next(request)

    assert run(mount_app(echo, read), scope(method="POST"), b"data")[1]["body"] == b"data"
    # a body streamed by middleware is gone
    assert run(mount_app(echo, stream), scope(method="POST"), b"data")[1]["body"] == b""


def test_app_cancelled_with_the_request():
    cancelled = []

    async def waits(scope, receive, send):
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.append(True)
            raise

    async def passthrough(request, call_next):
        return await call_next(request)

    async def main():
        task = asyncio.ensure_future(mount_app(waits, passthrough)(scope(), None, None))
        await asyncio.sleep(0.01)
        task.cancel()
        await asyncio.wait((task,))
        await asyncio.sleep(0)

    asyncio.run(main())
    assert cancelled == [True]


def test_body_stream_ends_on_disconnect():
    async def count(request, call_next):
        assert await request.body() == b""
        return await call_next(request)

    async def receive():
        return {"type": "http.disconnect"}

    sent = []

    async def send(message):
        sent.append(message)

    asyncio.run(mount_app(hello, count)(scope(method="POST"), receive, send))
    assert sent[1]["body"] == b"hello"


async def ws_app(scope, receive, send):
    await receive()
    await send({"type": "websocket.accept"})


def test_middleware_sees_the_app_root_path():
    seen = []

    async def look(request, call_next):
        seen.append(request.root_path)
        return await call_next(request)

    async def look_ws(ws, call_next):
        seen.append(ws.root_path)
        await call_next(ws)

    router = Router()
    router.add_middleware(look)
    router.add_middleware(look_ws, websocket=True)
    router.mount("/m", hello)
    dispatch = dispatch_mounts(router.compile_mounts(), hello)
    run(dispatch, scope("/proxy/m/x", root_path="/proxy"))
    run(dispatch, scope("/m/x"))
    run(dispatch, scope("/proxy/m/x", type="websocket", root_path="/proxy"))
    assert seen == ["/proxy", "", "/proxy"]


def test_websocket_middleware():
    def ws_mount(middleware):
        router = Router()
        router.add_middleware(middleware, websocket=True)
        router.mount("/m", ws_app)
        (mount,) = router.compile_mounts()
        return mounted(mount)

    async def allow(ws, call_next):
        assert ws.url.path == "/m/x"
        await call_next(ws)

    async def deny(ws, call_next):
        raise Unauthorized()

    async def busy(ws, call_next):
        raise WebSocketException(1013, "busy")

    async def ignore(ws, call_next):
        pass

    async def late(ws, call_next):
        await call_next(ws)
        raise WebSocketException(1011)

    ws = scope(type="websocket")
    assert run(ws_mount(allow), ws) == [{"type": "websocket.accept"}]
    assert run(ws_mount(deny), ws) == [{"type": "websocket.close", "code": 1008, "reason": "Unauthorized"}]
    assert run(ws_mount(busy), ws) == [{"type": "websocket.close", "code": 1013, "reason": "busy"}]
    assert run(ws_mount(ignore), ws) == [{"type": "websocket.close", "code": 1000, "reason": ""}]
    with pytest.raises(WebSocketException):
        run(ws_mount(late), ws)

    async def http_late(ws, call_next):
        await call_next(ws)
        raise Unauthorized()

    with pytest.raises(Unauthorized):
        run(ws_mount(http_late), ws)
    seen = []

    async def lifespan(scope, receive, send):
        seen.append(scope["type"])

    router = Router()
    router.add_middleware(allow, websocket=True)
    router.mount("/m", lifespan)
    run(mounted(router.compile_mounts()[0]), {"type": "lifespan"})
    assert seen == ["lifespan"]
