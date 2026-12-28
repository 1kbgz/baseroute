import asyncio
import functools
import io
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

import pytest

from baseroute import APIKey, Identity, OpenAPI, Response, Router, current_request
from baseroute.mcp import _exchange

pytest.importorskip("fastmcp")
httpx = pytest.importorskip("httpx")

from apps import BACKENDS
from fastmcp import Client, Context
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.dependencies import Depends
from fastmcp.prompts import Prompt
from fastmcp.server.auth import RemoteAuthProvider, StaticTokenVerifier
from pydantic import AnyHttpUrl
from test_backends import ROOT_PATH_BACKENDS, _free_port, _serve

VERSION = "2026-07-28"


def rpc(method, headers=None, **params):
    meta = {
        "io.modelcontextprotocol/protocolVersion": VERSION,
        "io.modelcontextprotocol/clientCapabilities": {},
        "io.modelcontextprotocol/clientInfo": {"name": "test", "version": "1"},
        "progressToken": "p",
    }
    names = {"mcp-name": params["name"]} if "name" in params else {}
    return {
        "json": {"jsonrpc": "2.0", "id": 1, "method": method, "params": {**params, "_meta": meta}},
        "headers": {
            "accept": "application/json, text/event-stream",
            "mcp-protocol-version": VERSION,
            "mcp-method": method,
            **names,
            **(headers or {}),
        },
    }


def tool(name, headers=None, **arguments):
    return rpc("tools/call", headers, name=name, arguments=arguments)


async def request(app, method, path, **kwargs):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://localhost") as client:
        return await client.request(method, path, **kwargs)


def send(app, method, path, **kwargs):
    return asyncio.run(request(app, method, path, **kwargs))


def result(response):
    assert response.status_code == 200, response.text
    return response.json()["result"]["structuredContent"]["result"]


def events(text):
    return [json.loads(line.removeprefix("data: ")) for line in text.splitlines() if line.startswith("data: {")]


def add_router(**options):
    router = Router(prefix="/api")
    mcp = router.mcp(**options)

    @mcp.tool
    def add(a: int, b: int) -> int:
        return a + b

    return router, mcp


def test_call_tool():
    router, _ = add_router()
    response = send(router.asgi(), "POST", "/api/mcp", **tool("add", a=1, b=2))
    assert response.headers["content-type"] == "application/json"
    assert response.headers.get_list("content-length") == [str(len(response.content))]
    assert result(response) == 3


def test_tool_is_also_a_route():
    router = Router()
    mcp = router.mcp("/assistant")

    @mcp.tool
    @router.get("/items/{item}/stock")
    def get_stock(item: str) -> int:
        return {"plumbus": 5}.get(item, 0)

    app = router.asgi()
    assert send(app, "GET", "/items/plumbus/stock").text == "5"
    assert result(send(app, "POST", "/assistant", **tool("get_stock", item="plumbus"))) == 5


def test_tools_added_after_apply():
    router, mcp = add_router()
    app = router.asgi()

    @mcp.tool
    def late() -> str:
        return "late"

    assert result(send(app, "POST", "/api/mcp", **tool("late"))) == "late"


def test_other_ways_to_register():
    router, mcp = add_router()

    @mcp.tool("named", description="A tool")
    def by_name() -> str:
        return "named"

    @mcp.prompt("ask", description="A prompt")
    def by_prompt_name(item: str) -> str:
        return f"Is {item} in stock?"

    def added() -> str:
        return "added"

    mcp.add_tool(added)
    mcp.add_prompt(Prompt.from_function(by_prompt_name, name="ask_again"))
    app = router.asgi()
    assert result(send(app, "POST", "/api/mcp", **tool("named"))) == "named"
    assert result(send(app, "POST", "/api/mcp", **tool("added"))) == "added"
    for name in ("ask", "ask_again"):
        response = send(app, "POST", "/api/mcp", **rpc("prompts/get", name=name, arguments={"item": "plumbus"}))
        assert response.json()["result"]["messages"][0]["content"]["text"] == "Is plumbus in stock?"


def test_app_errors():
    async def silent(scope, receive, send):
        pass

    async def breaks(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"first", "more_body": True})
        raise ValueError("broken")

    async def main():
        with pytest.raises(RuntimeError, match="without a response"):
            await _exchange(silent, {}, b"")
        _, _, body = await _exchange(breaks, {}, b"")
        assert not isinstance(body, bytes)
        assert await anext(body) == b"first"
        with pytest.raises(ValueError, match="broken"):
            await anext(body)

    asyncio.run(main())


def add_count(mcp):
    @mcp.tool
    async def count(ctx: Context, to: int) -> int:
        for i in range(to):
            await ctx.report_progress(i + 1, to)
        return to


def test_streams_progress():
    router, mcp = add_router()
    add_count(mcp)
    response = send(router.asgi(), "POST", "/api/mcp", **tool("count", to=2))
    assert response.headers["content-type"].startswith("text/event-stream")
    first, second, last = events(response.text)
    assert [m["params"]["progress"] for m in (first, second)] == [1, 2]
    assert last["result"]["structuredContent"] == {"result": 2}


HANDSHAKE = {
    "json": {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "old", "version": "1"}},
    },
    "headers": {"accept": "application/json, text/event-stream"},
}


def test_initialize_handshake():
    router, _ = add_router()
    response = send(router.asgi(), "POST", "/api/mcp", **HANDSHAKE)
    assert response.status_code == 200
    (message,) = events(response.text)
    assert message["result"]["protocolVersion"] == "2025-06-18"


def test_get_is_405():
    router, _ = add_router()
    assert send(router.asgi(), "GET", "/api/mcp", headers={"accept": "text/event-stream"}).status_code == 405


def whoami_router():
    router = Router(prefix="/api", middleware=[APIKey({"k": "me"})])
    mcp = router.mcp()

    @mcp.tool
    def whoami() -> str:
        identity = current_request().identity
        assert identity is not None and identity.subject is not None
        return identity.subject

    return router


def test_router_middleware_applies():
    app = whoami_router().asgi()
    assert send(app, "POST", "/api/mcp", **tool("whoami")).status_code == 401
    assert result(send(app, "POST", "/api/mcp", **tool("whoami", {"x-api-key": "k"}))) == "me"


def test_current_request_outside_a_tool():
    with pytest.raises(RuntimeError, match="MCP tool"):
        current_request()


def test_host_check():
    call = tool("add", {"host": "evil.example"}, a=1, b=2)
    router, _ = add_router()
    assert send(router.asgi(), "POST", "/api/mcp", **call).status_code == 421
    allowed, _ = add_router(allowed_hosts=["evil.example"])
    assert result(send(allowed.asgi(), "POST", "/api/mcp", **call)) == 3


def test_errors_are_masked():
    router, mcp = add_router()

    @mcp.tool
    def fails() -> str:
        raise ValueError("secret")

    response = send(router.asgi(), "POST", "/api/mcp", **tool("fails"))
    assert response.json()["result"]["isError"] is True
    assert "secret" not in response.text


def test_not_in_openapi():
    router, _ = add_router()
    assert OpenAPI().schema(router)["paths"] == {}


def test_path_parameters_rejected():
    with pytest.raises(ValueError, match="parameters"):
        Router().mcp("/{x}")
    router = Router(prefix="/{x}")
    router.mcp()
    with pytest.raises(ValueError, match="parameters"):
        router.compile()


def test_duplicate_path():
    router = Router()
    router.mcp()
    router.mcp()
    with pytest.raises(ValueError, match="duplicate route"):
        router.compile()


def test_missing_fastmcp(monkeypatch):
    monkeypatch.setitem(sys.modules, "fastmcp", None)
    with pytest.raises(ImportError, match=r"baseroute\[mcp\]"):
        Router().mcp()


def test_import_without_fastmcp():
    subprocess.run([sys.executable, "-c", "import baseroute, sys; assert 'fastmcp' not in sys.modules"], check=True)


def required(identity: Identity) -> str:
    return str(identity.subject)


def optional(who: Annotated[Identity | None, "caller"] = None) -> str:
    return str(who and who.subject)


class Caller:
    def __call__(self, identity: Identity) -> str:
        return required(identity)


@pytest.mark.parametrize("handler", [required, optional, Caller(), functools.partial(required)], ids=["required", "optional", "instance", "partial"])
@pytest.mark.parametrize("register", ["decorator", "named", "add_tool"])
def test_identity_cannot_be_an_argument(handler, register):
    # the client would fill it in, and so choose who it is
    if isinstance(handler, Caller) and register != "add_tool":
        pytest.skip("FastMCP's decorator takes functions only")
    mcp = Router().mcp()
    with pytest.raises(TypeError, match="current_request"):
        if register == "decorator":
            mcp.tool(handler)
        elif register == "named":
            mcp.tool("caller", description="Who called")(handler)
        else:
            mcp.add_tool(handler)
    assert asyncio.run(mcp.list_tools()) == []


def test_identity_from_a_dependency():
    router = Router(prefix="/api", middleware=[APIKey({"k": "me"})])
    mcp = router.mcp()

    @mcp.tool
    @router.get("/whoami")
    def whoami(identity: Annotated[Identity, Depends(lambda: current_request().identity)]) -> str:
        return str(identity.subject)

    app = router.asgi()
    assert send(app, "GET", "/api/whoami", headers={"x-api-key": "k"}).text == "me"
    assert result(send(app, "POST", "/api/mcp", **tool("whoami", {"x-api-key": "k"}))) == "me"


def recorded_lifespan(fail_first=False):
    seen = []

    @asynccontextmanager
    async def lifespan(server):
        seen.append("start")
        if fail_first and len(seen) == 1:
            raise RuntimeError("not yet")
        yield {}
        seen.append("stop")

    return lifespan, seen


def test_lifespan_starts_once():
    lifespan, seen = recorded_lifespan()
    router, _ = add_router(lifespan=lifespan)
    app = router.asgi()

    async def main():
        responses = await asyncio.gather(*(request(app, "POST", "/api/mcp", **tool("add", a=i, b=1)) for i in range(20)))
        assert [result(r) for r in responses] == [i + 1 for i in range(20)]
        assert seen == ["start"]

    asyncio.run(main())
    assert seen == ["start", "stop"]


def test_new_loop_each_call():
    router, _ = add_router()
    app = router.asgi()
    assert [result(send(app, "POST", "/api/mcp", **tool("add", a=i, b=1))) for i in range(3)] == [1, 2, 3]


def test_failed_lifespan_is_retried():
    lifespan, seen = recorded_lifespan(fail_first=True)
    router, _ = add_router(lifespan=lifespan)
    app = router.asgi()

    async def main():
        with pytest.raises(RuntimeError, match="not yet"):
            await request(app, "POST", "/api/mcp", **tool("add", a=1, b=2))
        assert result(await request(app, "POST", "/api/mcp", **tool("add", a=1, b=2))) == 3

    asyncio.run(main())
    assert seen == ["start", "start", "stop"]


def add_waiting(mcp, finished):
    @mcp.tool
    async def wait(ctx: Context) -> str:
        try:
            await ctx.report_progress(1, 2)
            await asyncio.sleep(60)
            return "done"
        finally:
            finished.set()


def test_client_leaves_mid_stream():
    router, mcp = add_router()
    app = router.asgi()

    async def main():
        finished, left = asyncio.Event(), asyncio.Event()
        add_waiting(mcp, finished)
        call = httpx.Request("POST", "http://localhost/api/mcp", **tool("wait"))
        scope = {"type": "http", "method": "POST", "path": "/api/mcp", "query_string": b"", "headers": [(k.lower(), v) for k, v in call.headers.raw]}
        messages = [{"type": "http.request", "body": call.content, "more_body": False}]

        async def receive():
            if messages:
                return messages.pop()
            await left.wait()
            return {"type": "http.disconnect"}

        async def on_send(message):
            if message.get("body"):
                left.set()

        await asyncio.wait_for(app(scope, receive, on_send), 10)
        await asyncio.wait_for(finished.wait(), 10)

    asyncio.run(main())


def add_streaming(mcp, started, ended):
    @mcp.tool
    async def stream(ctx: Context) -> str:
        started.append(1)
        try:
            while True:
                await ctx.report_progress(1, 2)
                await asyncio.sleep(0.01)
        finally:
            ended.append(1)


async def until(condition):
    async with asyncio.timeout(10):
        while not condition():
            await asyncio.sleep(0.01)


def test_discarded_stream_is_cancelled():
    async def discard(request, call_next):
        await call_next(request)
        return Response("replaced")

    router = Router(prefix="/api", middleware=[discard])
    started, ended = [], []
    add_streaming(router.mcp(), started, ended)
    app = router.asgi()

    async def main():
        assert (await request(app, "POST", "/api/mcp", **tool("stream"))).text == "replaced"
        await until(lambda: ended)

    asyncio.run(main())
    assert (started, ended) == ([1], [1])


@pytest.mark.parametrize("kind", ["sync", "async"])
def test_tool_that_exits(kind):
    router, mcp = add_router()
    if kind == "sync":

        @mcp.tool
        def leave() -> str:
            sys.exit(2)
    else:

        @mcp.tool
        async def leave() -> str:
            raise SystemExit(2)

    app = router.wsgi()
    response = wsgi_send(app, "POST", "/api/mcp", **tool("leave"))
    assert response.json()["result"]["isError"] is True
    assert result(wsgi_send(app, "POST", "/api/mcp", **tool("add", a=1, b=2))) == 3


@pytest.mark.parametrize("register", ["decorator", "named", "add_prompt"])
def test_identity_cannot_be_a_prompt_argument(register):
    mcp = Router().mcp()
    with pytest.raises(TypeError, match="current_request"):
        if register == "decorator":
            mcp.prompt(required)
        elif register == "named":
            mcp.prompt("caller")(required)
        else:
            mcp.add_prompt(Prompt.from_function(required))
    assert asyncio.run(mcp.list_prompts()) == []


FORKS = """
import os, signal
from test_mcp import add_router, result, tool, wsgi_send

router, _ = add_router()
app = router.wsgi()
call = lambda: result(wsgi_send(app, "POST", "/api/mcp", **tool("add", a=1, b=2)))
assert call() == 3
pid = os.fork()
if pid == 0:
    signal.alarm(10)
    os._exit(0 if call() == 3 else 1)
assert os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]) == 0
"""


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs os.fork")
def test_wsgi_after_fork():
    done = subprocess.run([sys.executable, "-c", FORKS], check=False, cwd=Path(__file__).parent, capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr


def test_body_limit():
    router, _ = add_router()
    read = 0

    async def body():
        nonlocal read
        for _ in range(64):
            read += 1
            yield b" " * 1024 * 1024

    response = send(router.asgi(), "POST", "/api/mcp", content=body(), headers=tool("add")["headers"])
    assert response.status_code == 413
    # reading stops at the first chunk past 4 MiB
    assert read == 5


def test_lifespan_cancelled_on_startup():
    @asynccontextmanager
    async def lifespan(server):
        raise asyncio.CancelledError
        yield

    router, _ = add_router(lifespan=lifespan)

    async def main():
        with pytest.raises(RuntimeError, match="lifespan"):
            await asyncio.wait_for(request(router.asgi(), "POST", "/api/mcp", **tool("add", a=1, b=2)), 5)

    asyncio.run(main())


@asynccontextmanager
async def served_asgi(app):
    """`app` between the lifespan startup and shutdown events of a server."""
    received, sent = asyncio.Queue(), asyncio.Queue()
    scope = {"type": "lifespan", "asgi": {"version": "3.0", "spec_version": "2.3"}, "state": {}}
    task = asyncio.create_task(app(scope, received.get, sent.put))
    await received.put({"type": "lifespan.startup"})
    assert (await sent.get())["type"] == "lifespan.startup.complete"
    yield lambda **kwargs: request(app, "POST", "/api/mcp", **kwargs)
    await received.put({"type": "lifespan.shutdown"})
    assert (await sent.get())["type"] == "lifespan.shutdown.complete"
    await task


@asynccontextmanager
async def served_aiohttp(app):
    from aiohttp.test_utils import TestServer

    async with TestServer(app) as running, httpx.AsyncClient(base_url=str(running.make_url("/"))) as client:
        yield lambda **kwargs: client.post("/api/mcp", **kwargs)


def app_with_lifespan(framework, seen):
    @asynccontextmanager
    async def lifespan(app):
        seen.append("app start")
        yield
        seen.append("app stop")

    if framework == "fastapi":
        return pytest.importorskip("fastapi").FastAPI(lifespan=lifespan)
    if framework == "starlette":
        return pytest.importorskip("starlette.applications").Starlette(lifespan=lifespan)
    if framework == "litestar":
        return pytest.importorskip("litestar").Litestar(lifespan=[lifespan])
    if framework == "quart":
        app = pytest.importorskip("quart").Quart(__name__)

        @app.while_serving
        async def serving():
            async with lifespan(app):
                yield

        return app
    if framework == "aiohttp":
        app = pytest.importorskip("aiohttp.web").Application()
        app.cleanup_ctx.append(lifespan)
        return app
    app = pytest.importorskip("falcon.asgi").App()

    class Lifespan:
        async def process_startup(self, scope, event):
            seen.append("app start")

        async def process_shutdown(self, scope, event):
            seen.append("app stop")

    app.add_middleware(Lifespan())
    return app


@pytest.mark.parametrize("framework", ["fastapi", "starlette", "litestar", "quart", "falcon-asgi", "aiohttp"])
def test_lifespan_stops_before_the_apps_own(framework):
    seen = []

    @asynccontextmanager
    async def lifespan(server):
        seen.append("mcp start")
        yield {}
        seen.append("mcp stop")

    router, _ = add_router(lifespan=lifespan)
    app = router.apply(app_with_lifespan(framework, seen))
    served = served_aiohttp if framework == "aiohttp" else served_asgi

    async def main():
        async with served(app) as post:
            assert result(await post(**tool("add", a=1, b=2))) == 3
        assert seen == ["app start", "mcp start", "mcp stop", "app stop"]

    asyncio.run(main())


def test_lifespan_stops_with_a_plain_asgi_app():
    lifespan, seen = recorded_lifespan()
    router, _ = add_router(lifespan=lifespan)

    async def main():
        app = router.asgi()
        async with served_asgi(app) as post:
            assert result(await post(**tool("add", a=1, b=2))) == 3
        assert seen == ["start", "stop"]
        async with served_asgi(app):
            pass
        assert seen == ["start", "stop"]

    asyncio.run(main())


def test_failing_lifespan_cleanup_is_reported():
    @asynccontextmanager
    async def lifespan(server):
        yield {}
        raise ValueError("cannot close")

    router, _ = add_router(lifespan=lifespan)
    app = router.asgi()
    messages = [{"type": "lifespan.startup"}, {"type": "lifespan.shutdown"}]

    async def main():
        assert result(await request(app, "POST", "/api/mcp", **tool("add", a=1, b=2))) == 3

        async def receive():
            return messages.pop(0)

        async def ignore(message):
            pass

        with pytest.raises(ValueError, match="cannot close"):
            await app({"type": "lifespan"}, receive, ignore)

    asyncio.run(main())


def wsgi_send(app, method, path, **kwargs):
    with httpx.Client(transport=httpx.WSGITransport(app=app), base_url="http://localhost") as client:
        return client.request(method, path, **kwargs)


def wsgi_stream(app, call):
    """Call `app` as a server would, and return the iterable it sends the body from."""
    sent = httpx.Request("POST", "http://localhost/api/mcp", **call)
    environ = {
        "REQUEST_METHOD": "POST",
        "SCRIPT_NAME": "",
        "PATH_INFO": "/api/mcp",
        "QUERY_STRING": "",
        "SERVER_NAME": "localhost",
        "SERVER_PORT": "80",
        "SERVER_PROTOCOL": "HTTP/1.1",
        "CONTENT_TYPE": "application/json",
        "CONTENT_LENGTH": str(len(sent.content)),
        "wsgi.url_scheme": "http",
        "wsgi.input": io.BytesIO(sent.content),
        **{f"HTTP_{k.upper().replace('-', '_')}": v for k, v in sent.headers.items() if k not in ("content-type", "content-length")},
    }
    return app(environ, lambda status, headers, exc_info=None: None)


def test_wsgi_call_tool():
    router, _ = add_router()
    assert result(wsgi_send(router.wsgi(), "POST", "/api/mcp", **tool("add", a=1, b=2))) == 3


def test_wsgi_streams_progress():
    router, mcp = add_router()
    release = threading.Event()

    @mcp.tool
    async def wait(ctx: Context) -> str:
        await ctx.report_progress(1, 2)
        await asyncio.to_thread(release.wait, 10)
        return "done" if release.is_set() else "timed out"

    body = wsgi_stream(router.wsgi(), tool("wait"))
    chunks = iter(body)
    (progress,) = events(next(chunks).decode())
    assert progress["method"] == "notifications/progress"
    release.set()
    (last,) = events(b"".join(chunks).decode())
    assert last["result"]["structuredContent"] == {"result": "done"}


def test_wsgi_threads_share_one_loop():
    lifespan, seen = recorded_lifespan()
    router, mcp = add_router(lifespan=lifespan)

    @mcp.tool
    async def loop_id(i: int) -> list[int]:
        await asyncio.sleep(0.001)
        return [i, id(asyncio.get_running_loop())]

    app = router.wsgi()
    with ThreadPoolExecutor(16) as pool:
        results = list(pool.map(lambda i: result(wsgi_send(app, "POST", "/api/mcp", **tool("loop_id", i=i))), range(200)))
    assert [i for i, _ in results] == list(range(200))
    assert len({loop for _, loop in results}) == 1
    assert seen == ["start"]


def test_wsgi_client_leaves_mid_stream():
    router, mcp = add_router()
    finished = threading.Event()
    add_waiting(mcp, finished)
    body = wsgi_stream(router.wsgi(), tool("wait"))
    assert b"notifications/progress" in next(iter(body))
    body.close()
    assert finished.wait(10)


def test_wsgi_current_request():
    app = whoami_router().wsgi()
    assert wsgi_send(app, "POST", "/api/mcp", **tool("whoami")).status_code == 401
    assert result(wsgi_send(app, "POST", "/api/mcp", **tool("whoami", {"x-api-key": "k"}))) == "me"


EXITS = """
from contextlib import asynccontextmanager
from test_mcp import add_router, result, tool, wsgi_send

@asynccontextmanager
async def lifespan(server):
    yield {}
    print("stop")

router, _ = add_router(lifespan=lifespan)
print(result(wsgi_send(router.wsgi(), "POST", "/api/mcp", **tool("add", a=1, b=2))))
"""


def test_wsgi_lifespan_stops_at_exit():
    done = subprocess.run([sys.executable, "-c", EXITS], check=False, cwd=Path(__file__).parent, capture_output=True, text=True, timeout=20)
    assert (done.returncode, done.stdout.split()) == (0, ["3", "stop"]), done.stderr


def fastmcp_auth():
    verifier = StaticTokenVerifier(tokens={"t": {"client_id": "c", "scopes": []}})
    return RemoteAuthProvider(token_verifier=verifier, authorization_servers=[AnyHttpUrl("https://idp.example")], base_url="https://api.example.com")


@pytest.mark.parametrize("kind", ["asgi", "wsgi"])
def test_fastmcp_auth(kind):
    router, _ = add_router(auth=fastmcp_auth())
    app, post = (router.asgi(), send) if kind == "asgi" else (router.wsgi(), wsgi_send)
    denied = post(app, "POST", "/api/mcp", **tool("add", a=1, b=2))
    assert denied.status_code == 401
    assert 'resource_metadata="https://api.example.com/.well-known/oauth-protected-resource/api/mcp"' in denied.headers["www-authenticate"]
    assert result(post(app, "POST", "/api/mcp", **tool("add", {"authorization": "Bearer t"}, a=1, b=2))) == 3


def test_auth_discovery_is_public():
    router = Router(prefix="/api", middleware=[APIKey({"k": "me"})])
    router.mcp(auth=fastmcp_auth())
    app = router.asgi()
    response = send(app, "GET", "/.well-known/oauth-protected-resource/api/mcp")
    assert response.status_code == 200
    assert response.json()["resource"] == "https://api.example.com/api/mcp"
    assert send(app, "POST", "/api/mcp", **tool("add")).status_code == 401


def test_custom_routes_are_not_served():
    router, mcp = add_router(auth=fastmcp_auth())

    @mcp.custom_route("/health", methods=["GET"])
    async def health(request):
        raise AssertionError("not served")

    app = router.asgi()
    assert send(app, "GET", "/health").status_code == 404
    assert send(app, "GET", "/api/health").status_code == 404


KEY = {"x-api-key": "key-1"}


@pytest.fixture(scope="module", params=BACKENDS)
def server(request):
    yield from _serve(request.param)


@pytest.fixture(scope="module", params=ROOT_PATH_BACKENDS)
def proxied(request):
    yield from _serve(request.param, "/proxy")


def test_fastmcp_client(server):
    _, port, _ = server
    steps = []

    async def on_progress(progress, total, message):
        steps.append((progress, total))

    async def main():
        async with Client(StreamableHttpTransport(f"http://127.0.0.1:{port}/tools/mcp", headers=KEY)) as client:
            assert sorted(t.name for t in await client.list_tools()) == ["add", "count", "late_progress", "whoami"]
            assert (await client.call_tool("add", {"a": 1, "b": 2})).data == 3
            assert (await client.call_tool("whoami")).data == "service"
            assert (await client.call_tool("count", {"to": 3}, progress_handler=on_progress)).data == 3

    asyncio.run(asyncio.wait_for(main(), 30))
    assert steps == [(1, 3), (2, 3), (3, 3)]


def test_wire(server):
    _, _, client = server
    assert client.post("/tools/mcp", **tool("add", a=1, b=2)).status_code == 401
    assert client.get("/tools/mcp", headers={"accept": "text/event-stream", **KEY}).status_code == 405
    response = client.post("/tools/mcp", **tool("add", KEY, a=1, b=2))
    assert result(response) == 3
    assert len(response.headers.get_list("content-length")) <= 1
    assert response.headers.get_list("content-type") == ["application/json"]
    handshake = client.post("/tools/mcp", json=HANDSHAKE["json"], headers={**HANDSHAKE["headers"], **KEY})
    (message,) = events(handshake.text)
    assert message["result"]["protocolVersion"] == "2025-06-18"


def test_client_leaves_before_the_first_event(server):
    backend, _, client = server
    if backend == "falcon-asgi":
        pytest.skip("falcon.asgi.App does not report that the client left")
    started = client.get("/tools/late", headers=KEY).json()["started"]
    with pytest.raises(httpx.ReadTimeout):
        client.post("/tools/mcp", timeout=0.2, **tool("late_progress", KEY))
    if backend.startswith("robyn"):
        # freed once Python collects garbage, which further requests bring about
        assert _poll(lambda: client.get("/tools/late", headers=KEY).json()["running"] == 0, 0)
    else:
        time.sleep(2)
        assert client.get("/tools/late", headers=KEY).json() == {"started": started + 1, "running": 0}


def _poll(condition, interval):
    deadline = time.monotonic() + 7
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(interval)
    return False


def test_header_text_outside_latin_1(server):
    _, _, client = server
    call = tool("add", KEY, a=1, b=2)
    call["headers"]["x-name"] = "日本".encode()
    assert result(client.post("/tools/mcp", **call)) == 3


STOPS = """
import asyncio, sys
from contextlib import asynccontextmanager
from test_mcp import add_router

@asynccontextmanager
async def lifespan(server):
    yield {}
    print("mcp stop", flush=True)

router, _ = add_router(lifespan=lifespan)
kind, port = sys.argv[1], int(sys.argv[2])
if kind == "robyn":
    from robyn import Robyn

    app = Robyn(__file__)

    async def stop():
        print("app stop", flush=True)

    app.shutdown_handler(stop)
    router.apply(app).start(host="127.0.0.1", port=port)
else:
    import uvicorn

    uvicorn.run(router.asgi(), host="127.0.0.1", port=port, log_level="error")
"""


@pytest.mark.skipif(sys.platform == "win32", reason="needs POSIX signals")
@pytest.mark.parametrize("kind, number, expected", [("uvicorn", signal.SIGTERM, ["mcp stop"]), ("robyn", signal.SIGINT, ["mcp stop", "app stop"])])
def test_lifespan_stops_on_signals(tmp_path, kind, number, expected):
    pytest.importorskip(kind)
    script = tmp_path / "app.py"
    script.write_text(STOPS)
    port = _free_port()
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).parent)}
    with subprocess.Popen([sys.executable, str(script), kind, str(port)], env=env, stdout=subprocess.PIPE, text=True) as process:
        try:
            assert _poll(lambda: _listening(port), 0.1)
            assert result(httpx.post(f"http://127.0.0.1:{port}/api/mcp", **tool("add", a=1, b=2))) == 3
            process.send_signal(number)
            output, _ = process.communicate(timeout=10)
        finally:
            process.kill()
    assert [line for line in output.splitlines() if line.endswith("stop")] == expected


def _listening(port):
    try:
        socket.create_connection(("127.0.0.1", port), 0.2).close()
    except OSError:
        return False
    return True


def test_root_path(proxied):
    _, _, client = proxied
    assert result(client.post("/tools/mcp", **tool("add", KEY, a=1, b=2))) == 3


def test_wsgi_discarded_stream_is_cancelled():
    router, mcp = add_router()
    started, ended = [], []
    add_streaming(mcp, started, ended)
    body = wsgi_stream(router.wsgi(), tool("stream"))
    body.close()
    del body
    asyncio.run(until(lambda: ended))
    assert (started, ended) == ([1], [1])
