import asyncio
import contextvars
import io
import json
import subprocess
import sys
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from datetime import date
from typing import Annotated
from urllib.parse import urlencode

import pytest

from baseroute import (
    APIKey,
    Body,
    Headers,
    HTTPException,
    Identity,
    PathPattern,
    Query,
    Request,
    Response,
    Router,
    StreamingResponse,
    WebSocket,
    WebSocketDisconnect,
    WebSocketException,
    apply,
)
from baseroute.backends import backend_for
from baseroute.backends._sync import _complete, run, run_response
from baseroute.responses import to_response


def call(router: Router, method: str, path: str, path_params=None, query=(), **kwargs) -> Response:
    routes, _ = router.compile()
    (route,) = [r for r in routes if r.pattern.template == path]
    url = path + (f"?{urlencode(query)}" if query else "")
    return asyncio.run(route.dispatch(Request(method, url, path_params=path_params or {}, **kwargs)))


def invalid_errors(response: Response) -> list:
    return json.loads(response.body)["detail"]


def test_path_pattern():
    p = PathPattern("/u/{id:int}/{key:uuid}/{rest:path}")
    assert p.params == [("id", "int"), ("key", "uuid"), ("rest", "path")]
    assert p.render("flask") == "/u/<id>/<key>/<path:rest>"
    assert p.render("robyn") == "/u/:id/:key/*rest"
    assert p.render("aiohttp") == "/u/{id}/{key}/{rest:.+}"
    assert p.render("litestar") == "/u/{id:str}/{key:str}/{rest:path}"
    key = "12345678-abcd-1234-abcd-1234567890ab"
    assert p.convert({"id": "1", "key": key, "rest": "a/b"}) == {"id": 1, "key": uuid.UUID(key), "rest": "a/b"}
    assert p.convert({"id": "x", "key": key, "rest": "a"}) is None
    assert p.convert({"id": "1"}) is None
    with pytest.raises(ValueError, match="unknown converter"):
        PathPattern("/{id:nope}")
    with pytest.raises(ValueError, match="unknown dialect"):
        p.render("django")


def test_invalid_path_fails_at_registration():
    router = Router()
    with pytest.raises(ValueError, match="must start with"):
        router.get("items")(lambda: None)


def test_prefixes_join():
    inner = Router(prefix="/v1/")
    inner.get("/")(lambda: "root")
    inner.get("/x")(lambda: "x")
    outer = Router(prefix="/api")
    outer.include(inner, prefix="/inner")
    routes, _ = outer.compile()
    assert [r.pattern.template for r in routes] == ["/api/inner/v1", "/api/inner/v1/x"]


def test_trailing_slash():
    last = Router(trailing_slash=True)
    last.get("/")(lambda: "list")
    last.get("/{name}")(lambda name: name)
    last.websocket("/")(_noop_socket)
    api = Router(prefix="/api/v1")
    api.get("/")(lambda: "api")
    api.include(last, prefix="/last")
    api.include(Router(prefix="/x/", trailing_slash=True), prefix="/y")
    routes, sockets = api.compile()
    assert [r.pattern.template for r in routes] == ["/api/v1", "/api/v1/last/", "/api/v1/last/{name}"]
    assert [s.pattern.template for s in sockets] == ["/api/v1/last/"]
    top = Router(trailing_slash=True)
    top.get("/")(lambda: "top")
    assert [r.pattern.template for r in top.compile()[0]] == ["/"]


async def _noop_socket(ws):
    pass


def test_methods_group_by_path_and_duplicates_fail():
    router = Router()
    router.get("/a")(lambda: "get")
    router.post("/a")(lambda: "post")
    routes, _ = router.compile()
    assert len(routes) == 1 and routes[0].methods == ("GET", "POST")
    router.get("/a")(lambda: "again")
    with pytest.raises(ValueError, match="duplicate route GET /a"):
        router.compile()


def test_method_not_allowed_and_head():
    router = Router()
    router.get("/a")(lambda: "get")
    assert call(router, "HEAD", "/a").text == "get"
    response = call(router, "POST", "/a")
    assert response.status == 405
    assert response.headers["allow"] == "GET"


def test_route_without_middleware():
    async def later():
        return "later"

    router = Router()
    router.get("/n/{n:int}")(lambda n: n)
    # a sync handler can return an awaitable
    router.post("/n/{n:int}")(lambda n: later())
    assert call(router, "GET", "/n/{n:int}", {"n": "x"}).status == 404
    assert call(router, "POST", "/n/{n:int}", {"n": "1"}).text == "later"
    (route,) = router.compile()[0]
    assert route.endpoint("HEAD") is route.endpoint("GET") is not route.endpoint("POST")


def test_middleware_order_and_laziness():
    calls = []
    router = Router()
    child = Router()
    router.include(child)
    child.get("/a")(lambda: calls.append("handler") or "ok")

    def recorder(name):
        async def mw(request, call_next):
            calls.append(f"{name}:in")
            response = await call_next(request)
            calls.append(f"{name}:out")
            return response

        return mw

    # registered after include and after the route: still applies, because nothing binds until compile
    router.middleware(recorder("outer"))
    child.middleware(recorder("inner"))
    assert call(router, "GET", "/a").text == "ok"
    assert calls == ["outer:in", "inner:in", "handler", "inner:out", "outer:out"]


def test_include_middleware_runs_for_the_included_routes():
    calls = []

    async def record(request, call_next):
        calls.append(request.path)
        return await call_next(request)

    child = Router()
    child.get("/c")(lambda: "c")
    router = Router()
    router.get("/own")(lambda: "own")
    router.include(child, prefix="/sub", middleware=[record])
    assert call(router, "GET", "/sub/c").text == "c"
    assert call(router, "GET", "/own").text == "own"
    assert calls == ["/sub/c"]


def test_annotated_metadata_validates_parameters():
    from pydantic import AfterValidator, BaseModel, Field, StringConstraints, WrapValidator

    class Rec(BaseModel):
        note: str

    seen = []

    def wrap(value, handler):
        seen.append(value)
        return handler(value)

    router = Router()

    @router.post("/send")
    def send(data: Annotated[list[Rec] | Rec, WrapValidator(wrap), Body()]):
        return {"type": type(data).__name__}

    @router.post("/upper")
    def upper(rec: Annotated[Rec, AfterValidator(lambda r: Rec(note=r.note.upper()))]):
        return {"note": rec.note}

    @router.get("/n/{n:int}")
    def read(
        n: Annotated[int, AfterValidator(lambda v: v * 10)],
        code: Annotated[str, StringConstraints(max_length=3), Query(alias="c")],
        ids: Annotated[list[int], AfterValidator(sorted), Query()] = [],  # noqa: B006
        limit: Annotated[int, Field(gt=0)] = 1,
    ):
        return {"n": n, "code": code, "ids": ids, "limit": limit}

    assert json.loads(call(router, "POST", "/send", body=b'{"note": "a"}').body) == {"type": "Rec"}
    assert seen == [{"note": "a"}]
    assert json.loads(call(router, "POST", "/upper", body=b'{"note": "a"}').body) == {"note": "A"}
    response = call(router, "GET", "/n/{n:int}", {"n": "2"}, query=[("c", "abc"), ("ids", "3"), ("ids", "1")])
    assert json.loads(response.body) == {"n": 20, "code": "abc", "ids": [1, 3], "limit": 1}
    response = call(router, "GET", "/n/{n:int}", {"n": "2"}, query={"c": "abcd", "limit": "0"})
    assert [(e["loc"], e["type"]) for e in invalid_errors(response)] == [
        (["query", "c"], "string_too_long"),
        (["query", "limit"], "greater_than"),
    ]


def test_response_model_of_any_pydantic_type():
    from pydantic_core import core_schema

    class Custom:
        def __init__(self, v):
            self.v = v

        @classmethod
        def __get_pydantic_core_schema__(cls, source, handler):
            return core_schema.no_info_plain_validator_function(
                lambda x: x if isinstance(x, cls) else cls(x),
                serialization=core_schema.plain_serializer_function_ser_schema(lambda o: {"v": o.v}),
            )

    router = Router()
    router.get("/model", response_model=Custom)(lambda: Custom(3))

    @router.get("/annotated")
    def annotated() -> Custom:
        return Custom(4)

    router.get("/date", response_model=date)(lambda: date(2024, 1, 2))
    assert json.loads(call(router, "GET", "/model").body) == {"v": 3}
    assert json.loads(call(router, "GET", "/annotated").body) == {"v": 4}
    assert json.loads(call(router, "GET", "/date").body) == "2024-01-02"


def test_middleware_can_short_circuit_and_return_plain_values():
    router = Router()

    @router.middleware
    async def gate(request, call_next):
        if "token" not in request.query:
            return {"error": "no token"}, 403
        return await call_next(request)

    router.get("/a")(lambda: "ok")
    denied = call(router, "GET", "/a")
    assert denied.status == 403 and denied.text == '{"error":"no token"}'
    assert call(router, "GET", "/a", query={"token": "1"}).text == "ok"


def test_sync_middleware_and_websocket_handlers_rejected():
    router = Router()
    with pytest.raises(TypeError, match="async"):
        router.middleware(lambda request, call_next: None)
    with pytest.raises(TypeError, match="async"):
        router.websocket("/ws")(lambda ws: None)  # ty: ignore[invalid-argument-type]


def test_parameter_injection():
    router = Router()

    @router.get("/items/{item_id:int}")
    def handler(item_id: int, request: Request, flag: bool = False, ratio: float | None = None, name: str = "x"):
        return {"id": item_id, "method": request.method, "flag": flag, "ratio": ratio, "name": name}

    response = call(router, "GET", "/items/{item_id:int}", {"item_id": "5"}, query=[("flag", "yes"), ("ratio", "0.5")])
    assert response.text == '{"id":5,"method":"GET","flag":true,"ratio":0.5,"name":"x"}'
    invalid = call(router, "GET", "/items/{item_id:int}", {"item_id": "5"}, query={"flag": "maybe"})
    assert invalid.status == 422
    assert [e["loc"] for e in invalid_errors(invalid)] == [["query", "flag"]]


def test_path_parameter_without_converter_is_validated():
    router = Router()

    @router.get("/items/{item_id}")
    def handler(item_id: int):
        return {"id": item_id}

    assert call(router, "GET", "/items/{item_id}", {"item_id": "5"}).text == '{"id":5}'


def test_missing_required_query_parameter():
    router = Router()
    router.get("/search")(lambda q: q)
    missing = call(router, "GET", "/search")
    assert missing.status == 422
    assert invalid_errors(missing) == [{"type": "missing", "loc": ["query", "q"], "msg": "Field required", "input": None}]
    assert call(router, "GET", "/search", query={"q": "hi"}).text == "hi"


def test_to_response():
    assert to_response(None).status == 204
    assert to_response(b"\x00").headers["content-type"] == "application/octet-stream"
    assert to_response("hi").headers["content-type"].startswith("text/plain")
    assert to_response([1]).text == "[1]"
    response = to_response(("made", 201, {"x-a": "1"}))
    assert (response.status, response.text, response.headers["X-A"]) == (201, "made", "1")
    assert HTTPException(404).to_response().text == "Not Found"


def test_headers():
    headers = Headers([("Set-Cookie", "a=1"), ("set-cookie", "b=2")])
    assert headers.getall("SET-COOKIE") == ["a=1", "b=2"]
    assert len(headers) == 1 and list(headers) == ["Set-Cookie"]
    headers["set-cookie"] = "c=3"
    assert headers.multi_items() == [("set-cookie", "c=3")]
    headers.add("X-A", "1")
    del headers["x-a"]
    assert "x-a" not in headers


def test_request_body_helpers():
    request = Request("post", "/", body=b'{"a": 1}')
    assert request.method == "POST"
    assert asyncio.run(request.json()) == {"a": 1}
    assert asyncio.run(Request("GET", "/").json()) is None


def test_sync_handlers_run_in_a_thread_except_on_wsgi():
    router = Router()
    router.get("/")(lambda: threading.get_ident())
    (route,), _ = router.compile()
    assert json.loads(asyncio.run(route.dispatch(Request("GET", "/"))).body) != threading.get_ident()
    response, _ = run_response(route.dispatch(Request("GET", "/")))
    assert json.loads(response.body) == threading.get_ident()


def test_sync_verify_and_stream_iterator_run_in_a_thread_except_on_wsgi():
    router = Router(middleware=[APIKey(verify=lambda key: str(threading.get_ident()))])

    @router.get("/")
    async def idents(identity: Identity):
        def chunks():
            yield f"{identity.subject} {threading.get_ident()}"

        return StreamingResponse(chunks())

    (route,), _ = router.compile()
    headers = {"x-api-key": "k"}

    async def threaded():
        response = await route.dispatch(Request("GET", "/", headers=headers))
        assert isinstance(response, StreamingResponse)
        return b"".join([chunk async for chunk in response.body_iterator()])

    here = str(threading.get_ident())
    assert here not in asyncio.run(threaded()).decode().split()
    _, chunks = run_response(route.dispatch(Request("GET", "/", headers=headers)))
    assert chunks is not None
    assert b"".join(chunks).decode().split() == [here, here]


def test_wsgi_requests_reuse_idle_loops():
    router = Router()
    count: ContextVar[int] = ContextVar("count", default=0)
    background = []
    both_running = threading.Barrier(2, timeout=5)

    @router.get("/")
    async def index(wait: bool = False):
        count.set(count.get() + 1)
        background.append(asyncio.create_task(asyncio.sleep(10)))
        if wait:
            both_running.wait()
        return [id(asyncio.get_running_loop()), count.get()]

    (route,), _ = router.compile()

    def call_wsgi(query=""):
        response, _ = run_response(route.dispatch(Request("GET", "/" + query)))
        return json.loads(response.body)

    first, second = call_wsgi(), call_wsgi()
    assert first == second == [first[0], 1]
    assert all(task.cancelled() for task in background)
    with ThreadPoolExecutor(2) as pool:
        # a new thread takes an idle loop instead of creating one
        assert pool.submit(call_wsgi).result()[0] == first[0]
        # requests running at the same time each get their own loop
        concurrent = [pool.submit(call_wsgi, "?wait=true") for _ in range(2)]
        assert len({future.result()[0] for future in concurrent}) == 2


@pytest.mark.parametrize("wait", [False, True])
def test_wsgi_stream_closed_early_runs_cleanup(wait):
    router = Router()
    tag: ContextVar[str] = ContextVar("tag", default="")
    closed = []

    @router.get("/")
    def stream():
        tag.set("request")

        async def chunks():
            try:
                while True:
                    if wait:
                        await asyncio.sleep(0)
                    yield tag.get()
            finally:
                if wait:
                    await asyncio.sleep(0)
                closed.append(True)

        return StreamingResponse(chunks())

    (route,), _ = router.compile()
    for n in (1, 2):
        _, chunks = run_response(route.dispatch(Request("GET", "/")))
        assert chunks is not None and next(chunks) == b"request"
        chunks.close()
        assert closed == [True] * n


@pytest.mark.parametrize("wait", [False, True])
def test_wsgi_handlers_run_as_tasks_on_a_running_loop(wait):
    router = Router()
    loops = []

    @router.get("/")
    async def index():
        loop = asyncio.get_running_loop()
        loops.append(loop)
        # a timeout and a task group need a current task, whether or not the handler waits
        async with asyncio.timeout(5), asyncio.TaskGroup():
            if wait:
                await asyncio.sleep(0)
        return [asyncio.current_task() is not None, loop.is_running()]

    (route,), _ = router.compile()
    for _ in range(3):
        response, _ = run_response(route.dispatch(Request("GET", "/")))
        assert json.loads(response.body) == [True, True]
    # the timers the timeouts cancelled do not pile up on loops that never had to run
    assert not any(loop.is_running() or loop._scheduled for loop in loops)


@pytest.mark.parametrize("framework", ["flask", "falcon"])
def test_wsgi_body_is_read_only_when_used(framework):
    werkzeug_test = pytest.importorskip("werkzeug.test")
    router = Router()

    @router.post("/ignore")
    def ignore():
        return "ignored"

    @router.post("/body")
    async def body(request: Request):
        # a second read returns the same body, and streaming after it yields the body again
        first = await request.body()
        assert await request.body() == first
        return b"".join([chunk async for chunk in request.stream()])

    @router.post("/stream")
    async def stream(request: Request):
        return b"".join([chunk async for chunk in request.stream()])

    if framework == "flask":
        app = router.apply(pytest.importorskip("flask").Flask(__name__))
    else:
        app = router.apply(pytest.importorskip("falcon").App())
    for path, expected in (("/ignore", b"ignored"), ("/body", b"x" * 100_000), ("/stream", b"x" * 100_000)):
        source = io.BytesIO(b"x" * 100_000)
        environ = werkzeug_test.EnvironBuilder(method="POST", path=path, data=b"x" * 100_000).get_environ()
        environ["wsgi.input"] = source
        assert b"".join(app(environ, lambda status, headers, exc_info=None: None)) == expected
        # a handler that does not read the body does not read the input stream
        assert source.tell() == (0 if path == "/ignore" else 100_000)


def test_wsgi_handlers_that_wait():
    router = Router()

    @router.get("/future")
    async def future():
        loop = asyncio.get_running_loop()
        result = loop.create_future()
        loop.call_soon(result.set_result, "resolved")
        return await result

    @router.get("/thread")
    async def thread():
        # resolved from another thread, which has to wake the loop
        loop = asyncio.get_running_loop()
        result = loop.create_future()
        threading.Timer(0.01, loop.call_soon_threadsafe, [result.set_result, "woken"]).start()
        return await result

    @router.get("/timeout")
    async def timeout():
        try:
            async with asyncio.timeout(0.01):
                await asyncio.Event().wait()
        except TimeoutError:
            return "timed out"

    @router.get("/error")
    async def error(wait: bool = False):
        if wait:
            await asyncio.sleep(0)
        raise ValueError("boom")

    @router.get("/cancel")
    async def cancel():
        task = asyncio.current_task()
        assert task is not None
        task.cancel()
        await asyncio.sleep(0)

    routes = {route.pattern.template: route for route in router.compile()[0]}

    def call_wsgi(path, query=""):
        response, _ = run_response(routes[path].dispatch(Request("GET", path + query)))
        return response.body

    assert call_wsgi("/future") == b"resolved"
    assert call_wsgi("/thread") == b"woken"
    assert call_wsgi("/timeout") == b"timed out"
    for query in ("", "?wait=true"):
        with pytest.raises(ValueError, match="boom"):
            call_wsgi("/error", query)
    with pytest.raises(asyncio.CancelledError):
        call_wsgi("/cancel")


def test_wsgi_callbacks_and_background_tasks_run_before_tasks_are_cancelled():
    router = Router()
    steps = []

    async def background():
        steps.append("started")
        await asyncio.sleep(10)
        steps.append("finished")

    @router.get("/")
    async def index(task: bool = False):
        if task:
            asyncio.create_task(background())
        else:
            asyncio.get_running_loop().call_soon(steps.append, "called")

    (route,), _ = router.compile()
    run_response(route.dispatch(Request("GET", "/")))
    assert steps == ["called"]
    run_response(route.dispatch(Request("GET", "/?task=true")))
    assert steps == ["called", "started"]


def test_wsgi_app_called_from_a_running_loop():
    router = Router()
    router.get("/")(lambda: "ok")
    (route,), _ = router.compile()

    async def outer():
        dispatch = route.dispatch(Request("GET", "/"))
        try:
            run_response(dispatch)
        finally:
            dispatch.close()

    with pytest.raises(RuntimeError, match="running event loop"):
        asyncio.run(outer())


def test_wsgi_requests_from_many_threads():
    router = Router()
    tag: ContextVar[int | None] = ContextVar("tag", default=None)

    @router.get("/")
    async def index(n: int):
        previous = tag.get()
        tag.set(n)
        if n % 2:
            await asyncio.sleep(0)
        return [previous, tag.get()]

    (route,), _ = router.compile()

    def call_wsgi(n):
        response, _ = run_response(route.dispatch(Request("GET", f"/?n={n}")))
        return json.loads(response.body)

    with ThreadPoolExecutor(8) as pool:
        assert list(pool.map(call_wsgi, range(400))) == [[None, n] for n in range(400)]


def test_websocket_context_isolated_on_wsgi():
    tag: ContextVar[str | None] = ContextVar("tag", default=None)

    async def handler():
        previous = tag.get()
        tag.set("set")
        return previous

    assert [run(handler()) for _ in range(3)] == [None] * 3


def test_unknown_app_type():
    with pytest.raises(TypeError, match="does not know how"):
        backend_for(object())
    with pytest.raises(TypeError):
        apply(Router(), object())


def test_quart_is_not_flask():
    # Quart subclasses flask's sansio App, so the class itself has to win over its bases
    quart = pytest.importorskip("quart")
    assert backend_for(quart.Quart(__name__)) == "quart"


class FakeWebSocket(WebSocket):
    def __init__(self, *args, messages=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.inbox = list(messages)
        self.sent, self.events = [], []

    async def _accept(self):
        self.events.append("accept")

    async def _receive(self):
        if not self.inbox:
            raise WebSocketDisconnect(1000)
        return self.inbox.pop(0)

    async def _send(self, data):
        self.sent.append(data)

    async def _close(self, code, reason):
        self.events.append(f"close:{code}" + (f":{reason}" if reason else ""))


def run_ws(router: Router, ws: WebSocket) -> None:
    _, sockets = router.compile()
    asyncio.run(sockets[0].dispatch(ws))


def test_websocket_lifecycle():
    router = Router()

    @router.websocket("/ws/{room:int}")
    async def handler(ws: WebSocket, room: int, user: str):
        async for message in ws:
            await ws.send_json({"room": room, "user": user, "message": message})

    ws = FakeWebSocket("/ws/1?user=bob", path_params={"room": "1"}, messages=["hi"])
    run_ws(router, ws)
    assert ws.sent == ['{"room":1,"user":"bob","message":"hi"}']
    assert ws.events == ["accept"] and ws.closed

    bad_path = FakeWebSocket("/ws/x?user=bob", path_params={"room": "x"})
    run_ws(router, bad_path)
    assert bad_path.events == ["close:1008:Not Found"]

    missing_query = FakeWebSocket("/ws/1", path_params={"room": "1"})
    run_ws(router, missing_query)
    assert missing_query.events == ["close:1008:query.user: Field required"]


def test_websocket_closed_after_handler_returns():
    router = Router()

    @router.websocket("/ws")
    async def handler(ws):
        await ws.send_text(await ws.receive_text())

    ws = FakeWebSocket("/ws", messages=[b"raw"])
    run_ws(router, ws)
    assert ws.sent == ["raw"] and ws.events == ["accept", "close:1000"]


def test_websocket_accepted_by_handler():
    router = Router()

    @router.websocket("/ws", accept=False)
    async def handler(ws, refuse: bool = False):
        ws.events.append("handler")
        if refuse:
            raise WebSocketException(1013, "busy")
        await ws.accept()
        await ws.accept()
        await ws.send_text("hi")

    ws = FakeWebSocket("/ws")
    run_ws(router, ws)
    assert ws.events == ["handler", "accept", "close:1000"] and ws.sent == ["hi"]
    refused = FakeWebSocket("/ws?refuse=true")
    run_ws(router, refused)
    assert refused.events == ["handler", "close:1013:busy"]


def test_websocket_send_after_client_left():
    class Gone(FakeWebSocket):
        async def _send(self, data):
            self.sent.append(data)
            raise WebSocketDisconnect(1006)

    router = Router()

    @router.websocket("/ws")
    async def handler(ws):
        with pytest.raises(WebSocketDisconnect):
            await ws.send_text("lost")
        # known to be closed, so the backend is not asked again
        with pytest.raises(WebSocketDisconnect):
            await ws.send_json({"also": "lost"})
        with pytest.raises(WebSocketDisconnect):
            await ws.send_bytes(b"lost")

    ws = Gone("/ws")
    run_ws(router, ws)
    assert ws.sent == ["lost"] and ws.events == ["accept"]


def test_falcon_wsgi_rejects_websockets():
    falcon = pytest.importorskip("falcon")
    router = Router()
    router.websocket("/ws")(_noop_ws)
    with pytest.raises(ValueError, match="falcon.asgi.App"):
        router.apply(falcon.App())


def test_robyn_rejects_websocket_path_params():
    robyn = pytest.importorskip("robyn")
    router = Router()
    router.websocket("/ws/{room}")(_noop_ws)
    with pytest.raises(ValueError, match="path parameters"):
        router.apply(robyn.Robyn(__file__))


async def _noop_ws(ws):
    pass


def test_websocket_exception_sets_close_code():
    router = Router()

    @router.websocket("/ws")
    async def handler(ws):
        raise WebSocketException(4001, "nope")

    ws = FakeWebSocket("/ws", headers={"cookie": "a=1"})
    run_ws(router, ws)
    assert ws.events == ["accept", "close:4001:nope"]
    assert ws.cookies == {"a": "1"} and ws.query == {}


def test_direct_hands_plain_json_to_the_framework():
    from pydantic import BaseModel

    class Item(BaseModel):
        id: int

    router = Router()

    @router.get("/dict/{n:int}")
    def plain(n: int):
        return {"n": n}

    @router.get("/list")
    async def items():
        return [1, 2]

    @router.get("/model", response_model=Item)
    def model():
        return {"id": 1, "extra": "dropped"}

    @router.get("/count", response_model=int)
    def count():
        return 3

    @router.get("/nothing", response_model=Item | None)
    def nothing():
        return None

    @router.get("/text")
    def text():
        return "hi"

    @router.get("/created", status=201)
    def created():
        return {"ok": True}

    @router.get("/tuple")
    def pair():
        return {"ok": True}, 202

    @router.get("/missing")
    def missing(q: int):
        return {"q": q}

    tagged = Router()

    @tagged.middleware
    async def tag(request, call_next):
        response = await call_next(request)
        response.headers["x-tag"] = "1"
        return response

    @tagged.get("/tagged")
    def tagged_route():
        return {"ok": True}

    router.include(tagged)
    routes = {r.pattern.template: r for r in router.compile()[0]}

    async def respond(response, native):
        return "response", native, response

    def direct(path: str, method: str = "GET", path_params=None):
        calls = routes[path].direct(
            lambda native: Request(native, path, path_params=path_params or {}), respond, lambda data, native: ("json", native, data)
        )
        return asyncio.run(calls[method](method))

    assert direct("/dict/{n:int}", path_params={"n": "4"}) == ("json", "GET", {"n": 4})
    assert direct("/dict/{n:int}", "HEAD", path_params={"n": "4"}) == ("json", "HEAD", {"n": 4})
    assert direct("/list") == ("json", "GET", [1, 2])
    assert direct("/model") == ("json", "GET", {"id": 1})
    # anything else is a baseroute response, for `respond`
    kind, native, response = direct("/dict/{n:int}", path_params={"n": "x"})
    assert (kind, native, response.status) == ("response", "GET", 404)
    _, _, response = direct("/count")
    assert response.body == b"3" and response.headers["content-type"] == "application/json"
    _, _, response = direct("/nothing")
    assert (response.status, response.body) == (200, b"null")
    assert direct("/text")[2].body == b"hi"
    assert direct("/created")[2].status == 201
    assert direct("/tuple")[2].status == 202
    assert json.loads(direct("/missing")[2].body)["detail"][0]["loc"] == ["query", "q"]
    # middleware works on responses, so its routes always get one
    _, _, response = direct("/tagged")
    assert json.loads(response.body) == {"ok": True} and response.headers["x-tag"] == "1"


def test_wsgi_run_on_other_event_loops():
    # loops that are not asyncio's own, like uvloop's, have none of the internals the first step uses
    class Runner:
        def get_loop(self):
            return object()

        def run(self, coro, context):
            return context.run(asyncio.run, coro)

    async def handler():
        await asyncio.sleep(0)
        return "done"

    assert _complete(Runner(), handler(), contextvars.copy_context()) == "done"  # ty: ignore[invalid-argument-type]


def test_wsgi_exit_after_executor_use():
    # an idle loop whose default executor was used must close cleanly at exit (this hung on Python 3.11)
    code = "import asyncio; from baseroute.backends._sync import run; print(run(asyncio.to_thread(int, 1)))"
    result = subprocess.run([sys.executable, "-c", code], check=False, capture_output=True, text=True, timeout=30)
    assert (result.returncode, result.stdout, result.stderr) == (0, "1\n", "")
