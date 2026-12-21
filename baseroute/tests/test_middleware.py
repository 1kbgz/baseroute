import asyncio

import pytest
from test_router import FakeWebSocket, run_ws

from baseroute import CORS, HTTPException, Identity, Middleware, Request, Response, Router, Unauthorized, WebSocketException


def send(router: Router, method: str, path: str, headers=()) -> Response:
    routes = {r.pattern.template: r for r in router.compile()[0]}
    return asyncio.run(routes[path].dispatch(Request(method, path, headers=headers)))


def cors_router(**kwargs) -> Router:
    router = Router(middleware=[CORS(**kwargs)])
    router.get("/a")(lambda: "a")
    router.post("/a")(lambda: "posted")
    return router


def test_cors_preflight_allowed():
    router = cors_router(allow_origins=["https://app.example"], allow_methods=["GET", "POST"], allow_headers=["X-Token"], max_age=60)
    response = send(
        router,
        "OPTIONS",
        "/a",
        {"origin": "https://app.example", "access-control-request-method": "POST", "access-control-request-headers": "x-token"},
    )
    assert response.status == 200
    assert response.headers["access-control-allow-origin"] == "https://app.example"
    assert response.headers["access-control-allow-methods"] == "GET, POST"
    assert response.headers["access-control-allow-headers"] == "x-token"
    assert response.headers["access-control-max-age"] == "60"
    assert response.headers["vary"] == "Origin"


def test_cors_preflight_denied():
    router = cors_router(allow_origins=["https://app.example"])
    response = send(
        router,
        "OPTIONS",
        "/a",
        {"origin": "https://evil.example", "access-control-request-method": "DELETE", "access-control-request-headers": "x-other"},
    )
    assert response.status == 400
    assert response.text == "Disallowed CORS origin, method, headers"


def test_cors_simple_request_headers():
    router = cors_router(allow_origins=["*"], expose_headers=["x-total"])
    response = send(router, "GET", "/a", {"origin": "https://any.example"})
    assert response.text == "a"
    assert response.headers["access-control-allow-origin"] == "*"
    assert response.headers["access-control-expose-headers"] == "x-total"
    assert "access-control-allow-origin" not in send(router, "GET", "/a").headers


def test_cors_credentials_echo_origin_and_regex():
    router = cors_router(allow_origin_regex=r"https://.*\.example", allow_credentials=True)
    response = send(router, "GET", "/a", {"origin": "https://sub.example"})
    assert response.headers["access-control-allow-origin"] == "https://sub.example"
    assert response.headers["access-control-allow-credentials"] == "true"
    assert "access-control-allow-origin" not in send(router, "GET", "/a", {"origin": "https://other.test"}).headers


def test_cors_wildcard_methods_and_headers():
    router = cors_router(allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])
    headers = {"origin": "https://x", "access-control-request-method": "PATCH", "access-control-request-headers": "x-a, x-b"}
    response = send(router, "OPTIONS", "/a", headers)
    assert response.headers["access-control-allow-methods"] == "PATCH"
    assert response.headers["access-control-allow-headers"] == "x-a, x-b"


def test_preflight_middleware_adds_options_route():
    router = cors_router(allow_origins=["*"])
    (route,) = router.compile()[0]
    assert route.methods == ("GET", "POST", "OPTIONS")
    response = send(router, "OPTIONS", "/a")
    assert response.status == 204 and response.headers["allow"] == "GET, POST, OPTIONS"
    plain = Router()
    plain.get("/b")(lambda: "b")
    assert plain.compile()[0][0].methods == ("GET",)


def test_existing_options_handler_is_kept():
    router = cors_router(allow_origins=["*"])
    router.options("/a")(lambda: "custom")
    assert send(router, "OPTIONS", "/a").text == "custom"


def test_per_route_middleware_runs_inside_router_middleware():
    calls = []

    def recorder(name):
        async def mw(request, call_next):
            calls.append(name)
            return await call_next(request)

        return mw

    router = Router(middleware=[recorder("router")])
    router.get("/a", middleware=[recorder("route")])(lambda: calls.append("handler") or "ok")
    router.get("/b")(lambda: "b")
    send(router, "GET", "/a")
    assert calls == ["router", "route", "handler"]
    calls.clear()
    send(router, "GET", "/b")
    assert calls == ["router"]


class Auth(Middleware):
    async def http(self, request, call_next):
        self.authenticate(request)
        return await call_next(request)

    async def websocket(self, ws, call_next):
        self.authenticate(ws)
        await call_next(ws)

    def authenticate(self, conn):
        if conn.headers.get("authorization") != "secret":
            raise Unauthorized()
        conn.identity = Identity("alice", frozenset({"read"}), scheme="test")


def test_identity_injection():
    router = Router()
    router.get("/me", middleware=[Auth()])(lambda identity: identity.subject)

    @router.get("/maybe")
    def maybe(identity: Identity | None = None):
        return identity.subject if identity else "anonymous"

    @router.get("/required")
    def required(identity: Identity):
        return "unreachable"

    assert send(router, "GET", "/me", {"authorization": "secret"}).status == 422  # named, not annotated: a query parameter
    assert send(router, "GET", "/maybe").text == "anonymous"
    assert send(router, "GET", "/required").status == 401


def test_identity_set_by_middleware():
    router = Router(middleware=[Auth()])

    @router.get("/me")
    def me(identity: Identity):
        return {"subject": identity.subject, "scopes": sorted(identity.scopes)}

    assert send(router, "GET", "/me").status == 401
    assert send(router, "GET", "/me", {"authorization": "secret"}).text == '{"subject":"alice","scopes":["read"]}'


def test_websocket_middleware_rejects_before_accept():
    router = Router(middleware=[Auth()])

    @router.websocket("/ws")
    async def handler(ws, identity: Identity):
        await ws.send_text(identity.subject)

    denied = FakeWebSocket("/ws")
    run_ws(router, denied)
    assert denied.events == ["close:1008:Unauthorized"]
    allowed = FakeWebSocket("/ws", headers={"authorization": "secret"})
    run_ws(router, allowed)
    assert allowed.events == ["accept", "close:1000"] and allowed.sent == ["alice"]


def test_websocket_function_middleware():
    router = Router()

    @router.websocket_middleware
    async def require_token(ws, call_next):
        if ws.query.get("token") != "t":
            raise WebSocketException(4003, "bad token")
        ws.state["checked"] = True
        await call_next(ws)

    @router.websocket("/ws")
    async def handler(ws):
        await ws.send_text(str(ws.state["checked"]))

    rejected = FakeWebSocket("/ws")
    run_ws(router, rejected)
    assert rejected.events == ["close:4003:bad token"]
    ok = FakeWebSocket("/ws?token=t")
    run_ws(router, ok)
    assert ok.sent == ["True"]


def test_http_function_middleware_skips_websockets():
    router = Router()

    @router.middleware
    async def http_only(request, call_next):
        raise HTTPException(500)

    @router.websocket("/ws")
    async def handler(ws):
        await ws.send_text("ok")

    ws = FakeWebSocket("/ws")
    run_ws(router, ws)
    assert ws.sent == ["ok"]


def test_invalid_middleware():
    with pytest.raises(TypeError, match="Middleware instance or an async function"):
        Router(middleware=[object()])
