import asyncio
import json
import subprocess
import sys
from contextlib import asynccontextmanager

import pytest

from baseroute import APIKey, OpenAPI, Router, current_request

pytest.importorskip("fastmcp")
httpx = pytest.importorskip("httpx")

from fastmcp import Context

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


def test_body_limit():
    router, _ = add_router()
    call = tool("add", a=1, b=2)
    response = send(router.asgi(), "POST", "/api/mcp", content=b" " * (4 * 1024 * 1024 + 1), headers=call["headers"])
    assert response.status_code == 413
