import asyncio
import json
import time
from urllib.parse import parse_qs, urlparse

import jwt
import pytest

from baseroute import Identity, MemorySessionStore, OAuthBearer, OAuthLogin, Request, Response, Router, Sessions
from baseroute.login import _safe_next
from baseroute.tests.test_router import FakeWebSocket, run_ws

SECRET = "s" * 32


def dispatch(router: Router, path: str, cookies: dict | None = None, headers=()) -> Response:
    routes = {r.pattern.template: r for r in router.compile()[0]}
    cookie = "; ".join(f"{k}={v}" for k, v in (cookies or {}).items())
    request = Request("GET", f"http://testserver{path}", headers=[*headers, *([("cookie", cookie)] if cookie else [])])
    return asyncio.run(routes[path.split("?")[0]].dispatch(request))


def set_cookie(response) -> str:
    (header,) = response.headers.getall("set-cookie")
    return header.split(";")[0].split("=", 1)[1]


def session_router(sessions: Sessions) -> Router:
    router = Router(middleware=[sessions])

    @router.get("/count")
    def count(request: Request):
        request.session["n"] = request.session.get("n", 0) + 1
        return request.session["n"]

    @router.get("/read")
    def read(request: Request):
        return request.session

    @router.get("/clear")
    def clear(request: Request):
        request.session.clear()

    return router


def test_session_round_trip_and_tampering():
    sessions = Sessions("secret")
    router = session_router(sessions)
    first = dispatch(router, "/count")
    cookie = set_cookie(first)
    assert "httponly" in first.headers["set-cookie"].lower()
    assert dispatch(router, "/count", {"session": cookie}).body == b"2"
    assert dispatch(router, "/read", {"session": cookie}).headers.getall("set-cookie") == []
    payload, issued, signature = cookie.split(".")
    for forged in (f"{payload}.{issued}.AAAA", f"{payload}.{int(issued) + 1}.{signature}", "garbage", ""):
        assert dispatch(router, "/read", {"session": forged}).body == b"{}"
    assert dispatch(router, "/read", {"session": Sessions("other").dumps({"n": 5})}).body == b"{}"
    cleared = dispatch(router, "/clear", {"session": cookie})
    assert "max-age=0" in cleared.headers["set-cookie"].lower()


def test_session_expiry():
    sessions = Sessions("secret", max_age=10)
    old = sessions.dumps({"n": 1})
    payload, issued, _ = old.split(".")
    stale = f"{payload}.{int(issued) - 60}"
    stale = f"{stale}.{sessions._signature(stale)}"
    assert sessions.loads(old) == {"n": 1}
    assert sessions.loads(stale) == {}
    assert Sessions("secret").loads(Sessions("secret").dumps(["not", "a", "dict"])) == {}  # ty: ignore[invalid-argument-type]


def test_session_on_websockets_and_missing_middleware():
    sessions = Sessions("secret")
    router = Router(middleware=[sessions])

    @router.websocket("/ws")
    async def ws_handler(ws):
        await ws.send_text(ws.session.get("name", "anon"))

    ws = FakeWebSocket("/ws", headers={"cookie": f"session={sessions.dumps({'name': 'ada'})}"})
    run_ws(router, ws)
    assert ws.sent == ["ada"]
    with pytest.raises(RuntimeError, match="Sessions"):
        _ = Request("GET", "/").session


def test_session_store_round_trip_and_revocation():
    store = MemorySessionStore()
    sessions = Sessions("secret", store=store)
    router = session_router(sessions)
    first = dispatch(router, "/count")
    cookie = set_cookie(first)
    session_id, signature = cookie.rsplit(".", 1)
    # the cookie holds only the signed id; the data is in the store
    assert asyncio.run(store.load(session_id)) == {"n": 1}
    assert dispatch(router, "/count", {"session": cookie}).body == b"2"
    assert set_cookie(dispatch(router, "/count", {"session": cookie})) == cookie
    assert dispatch(router, "/read", {"session": cookie}).headers.getall("set-cookie") == []
    for forged in (f"{session_id}.AAAA", session_id, f"{session_id}x.{signature}", sessions.dumps({"n": 9}), ""):
        assert dispatch(router, "/read", {"session": forged}).body == b"{}"
    # deleting from the store ends the session
    asyncio.run(store.delete(session_id))
    assert dispatch(router, "/read", {"session": cookie}).body == b"{}"
    # a session ended in the store gets a new id when written again
    assert set_cookie(dispatch(router, "/count", {"session": cookie})) != cookie


def test_session_store_clear_and_websockets():
    store = MemorySessionStore()
    sessions = Sessions("secret", store=store)
    router = session_router(sessions)
    cookie = set_cookie(dispatch(router, "/count"))
    session_id = cookie.rsplit(".", 1)[0]
    cleared = dispatch(router, "/clear", {"session": cookie})
    assert "max-age=0" in cleared.headers["set-cookie"].lower()
    assert asyncio.run(store.load(session_id)) is None

    @router.websocket("/ws")
    async def ws_handler(ws):
        await ws.send_text(str(ws.session.get("n", 0)))

    ws = FakeWebSocket("/ws", headers={"cookie": f"session={set_cookie(dispatch(router, '/count'))}"})
    run_ws(router, ws)
    assert ws.sent == ["1"]


def test_memory_session_store_expiry_and_bound(monkeypatch):
    store = MemorySessionStore(max_sessions=2)
    now = [1000.0]
    monkeypatch.setattr("baseroute.sessions.time.time", lambda: now[0])
    asyncio.run(store.save("a", {"x": 1}, 10))
    asyncio.run(store.save("b", {"x": 2}, None))
    loaded = asyncio.run(store.load("a"))
    assert loaded is not None
    loaded["x"] = 99
    # what load returns is a copy
    assert asyncio.run(store.load("a")) == {"x": 1}
    now[0] += 11
    assert asyncio.run(store.load("a")) is None
    asyncio.run(store.save("c", {"x": 3}, 10))
    now[0] += 11
    # a full store drops expired sessions before adding one
    asyncio.run(store.save("d", {"x": 4}, 10))
    assert set(store._sessions) == {"b", "d"}


@pytest.mark.parametrize(
    ("target", "expected"),
    [("/a?b=1", "/a?b=1"), ("//evil.example", "/"), ("https://evil.example", "/"), ("/\\evil.example", "/"), ("", "/")],
)
def test_safe_next(target, expected):
    assert _safe_next(target) == expected
    assert _safe_next(target, "/proxy") == (expected if target == expected else "/proxy/")


def test_login_needs_endpoints():
    with pytest.raises(TypeError):
        OAuthLogin(client_id="c")


class Provider:
    """Answers fetch_json calls the way a provider would."""

    def __init__(self, *, id_token_nonce=None, token_status=200, userinfo=None):
        self.calls = []
        self.id_token_nonce = id_token_nonce
        self.token_status = token_status
        self.userinfo = userinfo

    async def __call__(self, method, url, *, timeout, **kwargs):
        self.calls.append((method, url, kwargs))
        if url.endswith("/token"):
            if self.token_status != 200:
                return self.token_status, {"error": "invalid_grant", "error_description": "code expired"}
            tokens = {"access_token": f"access-{len(self.calls)}", "refresh_token": "refresh", "expires_in": 3600, "scope": "openid read"}
            if self.id_token_nonce is not None:
                claims = {"iss": "https://idp", "aud": "c", "sub": "ada", "exp": int(time.time()) + 60, "nonce": self.id_token_nonce}
                tokens["id_token"] = jwt.encode(claims, SECRET, "HS256")
            return 200, tokens
        if url.endswith("/userinfo"):
            return 200, self.userinfo
        if url.endswith("/openid-configuration"):
            return 200, {}
        raise AssertionError(url)


def login_app(monkeypatch, provider: Provider, **options) -> tuple[OAuthLogin, Router]:
    monkeypatch.setattr("baseroute.login.fetch_json", provider)
    login = OAuthLogin(client_id="c", authorization_url="https://idp/authorize", token_url="https://idp/token", **options)
    router = Router(middleware=[Sessions("secret")])
    router.include(login.router)
    members = Router(prefix="/members", middleware=[login.required()])

    @members.get("/token")
    async def token(request: Request, identity: Identity):
        return {"token": await login.access_token(request), "sub": identity.subject}

    router.include(members)
    return login, router


def start(router: Router) -> tuple[dict, str]:
    """Run /auth/login and return the authorization request parameters and the session cookie."""
    response = dispatch(router, "/auth/login?next=/members/token")
    return {k: v[0] for k, v in parse_qs(urlparse(response.headers["location"]).query).items()}, set_cookie(response)


def test_login_with_userinfo_and_refresh(monkeypatch):
    provider = Provider(userinfo={"id": 42, "login": "ada"})
    _, router = login_app(monkeypatch, provider, userinfo_url="https://idp/userinfo", client_secret="pw", token_auth="client_secret_post")
    params, cookie = start(router)
    assert params["code_challenge_method"] == "S256" and params["redirect_uri"] == "http://testserver/auth/callback"
    done = dispatch(router, f"/auth/callback?code=abc&state={params['state']}", {"session": cookie})
    assert done.headers["location"] == "/members/token"
    kwargs = provider.calls[0][2]
    assert kwargs["data"]["client_secret"] == "pw" and kwargs["data"]["code_verifier"]
    cookie = set_cookie(done)
    assert json.loads(dispatch(router, "/members/token", {"session": cookie}).body) == {"token": "access-1", "sub": "42"}

    session = Sessions("secret").loads(cookie)
    session["tokens"]["expires_at"] = int(time.time())
    expired = Sessions("secret").dumps(session)
    refreshed = dispatch(router, "/members/token", {"session": expired})
    assert json.loads(refreshed.body)["token"] == "access-3"
    assert provider.calls[-1][2]["data"]["grant_type"] == "refresh_token"
    assert Sessions("secret").loads(set_cookie(refreshed))["tokens"]["refresh_token"] == "refresh"


def test_login_checks_id_token_nonce(monkeypatch):
    async def static_key(self, token):
        return SECRET

    monkeypatch.setattr(OAuthBearer, "_signing_key", static_key)
    provider = Provider(id_token_nonce="wrong")
    _, router = login_app(monkeypatch, provider, issuer="https://idp", algorithms=["HS256"])
    params, cookie = start(router)
    response = dispatch(router, f"/auth/callback?code=abc&state={params['state']}", {"session": cookie})
    assert (response.status, response.body) == (401, b"ID token nonce does not match")
    params, cookie = start(router)
    provider.id_token_nonce = params["nonce"]
    done = dispatch(router, f"/auth/callback?code=abc&state={params['state']}", {"session": cookie})
    assert Sessions("secret").loads(set_cookie(done))["user"]["sub"] == "ada"


def test_login_errors(monkeypatch):
    _, router = login_app(monkeypatch, Provider(token_status=400))
    params, cookie = start(router)
    failed = dispatch(router, f"/auth/callback?code=abc&state={params['state']}", {"session": cookie})
    assert (failed.status, failed.body) == (401, b"token request failed: code expired")
    denied = dispatch(router, "/auth/callback?error=access_denied", {"session": cookie})
    assert (denied.status, denied.body) == (401, b"login failed: access_denied")
    assert dispatch(router, "/auth/callback?code=abc&state=x").status == 400


def test_session_with_valid_signature_but_bad_json():
    sessions = Sessions("secret")
    payload = f"bm90LWpzb24.{int(time.time())}"
    assert sessions.loads(f"{payload}.{sessions._signature(payload)}") == {}


def test_login_required_on_websockets(monkeypatch):
    login, _ = login_app(monkeypatch, Provider())
    ws_router = Router(middleware=[Sessions("secret"), login.required()])

    @ws_router.websocket("/ws")
    async def ws_handler(ws, identity: Identity):
        await ws.send_text(identity.subject)

    user = {"user": {"sub": "ada", "scopes": [], "claims": {}}}
    signed_in = FakeWebSocket("/ws", headers={"cookie": f"session={Sessions('secret').dumps(user)}"})
    run_ws(ws_router, signed_in)
    assert signed_in.sent == ["ada"]
    anonymous = FakeWebSocket("/ws")
    run_ws(ws_router, anonymous)
    assert anonymous.events == ["close:1008:Unauthorized"]


def test_access_token_without_login(monkeypatch):
    login, _ = login_app(monkeypatch, Provider())
    request = Request("GET", "/")
    request.session = {}
    assert asyncio.run(login.access_token(request)) is None


def test_provider_failures(monkeypatch):
    async def down(method, url, *, timeout, **kwargs):
        return 502, {}

    monkeypatch.setattr("baseroute.login.fetch_json", down)
    discovery = OAuthLogin(client_id="c", issuer="https://idp")
    router = Router(middleware=[Sessions("secret")])
    router.include(discovery.router)
    assert dispatch(router, "/auth/login").status == 503

    _, router = login_app(monkeypatch, Provider(token_status=500))
    params, cookie = start(router)
    assert dispatch(router, f"/auth/callback?code=abc&state={params['state']}", {"session": cookie}).status == 503


def test_userinfo_failures(monkeypatch):
    _, router = login_app(monkeypatch, Provider(userinfo=["not", "a", "dict"]), userinfo_url="https://idp/userinfo")
    params, cookie = start(router)
    response = dispatch(router, f"/auth/callback?code=abc&state={params['state']}", {"session": cookie})
    assert (response.status, response.body) == (401, b"userinfo request failed: 200")

    _, router = login_app(monkeypatch, Provider())
    params, cookie = start(router)
    response = dispatch(router, f"/auth/callback?code=abc&state={params['state']}", {"session": cookie})
    assert (response.status, response.body) == (401, b"the provider returned no ID token and has no userinfo endpoint")


def test_login_paths(monkeypatch):
    _, router = login_app(
        monkeypatch,
        Provider(userinfo={"sub": "ada"}),
        userinfo_url="https://idp/userinfo",
        prefix="",
        login_path="/login/oidc",
        callback_path="/login/oidc/callback",
        logout_path="/signout",
    )
    templates = {r.pattern.template for r in router.compile()[0]}
    assert {"/login/oidc", "/login/oidc/callback", "/signout"} <= templates
    response = dispatch(router, "/login/oidc?next=/members/token")
    params = {k: v[0] for k, v in parse_qs(urlparse(response.headers["location"]).query).items()}
    assert params["redirect_uri"] == "http://testserver/login/oidc/callback"
    done = dispatch(router, f"/login/oidc/callback?code=abc&state={params['state']}", {"session": set_cookie(response)})
    assert done.headers["location"] == "/members/token"
    # required() sends browsers to the configured login path
    redirect = dispatch(router, "/members/token", headers=[("accept", "text/html")])
    assert redirect.headers["location"] == "/login/oidc?next=%2Fmembers%2Ftoken"
    with pytest.raises(ValueError):
        OAuthLogin(client_id="c", issuer="https://idp", login_path="login")


def on_login_result(monkeypatch, on_login):
    _, router = login_app(monkeypatch, Provider(userinfo={"sub": "ada", "groups": ["ops"]}), userinfo_url="https://idp/userinfo", on_login=on_login)
    params, cookie = start(router)
    return dispatch(router, f"/auth/callback?code=abc&state={params['state']}", {"session": cookie})


def test_on_login_maps_or_refuses_users(monkeypatch):
    seen = []

    def accept(request, claims, tokens):
        seen.append((request.url.path, claims["sub"], tokens["access_token"]))
        return True

    done = on_login_result(monkeypatch, accept)
    assert Sessions("secret").loads(set_cookie(done))["user"] == {
        "sub": "ada",
        "scopes": ["openid", "read"],
        "claims": {"sub": "ada", "groups": ["ops"]},
    }
    assert seen == [("/auth/callback", "ada", "access-1")]

    async def map_user(request, claims, tokens):
        return Identity(f"user-{claims['sub']}", frozenset({"admin", "ops"}))

    user = Sessions("secret").loads(set_cookie(on_login_result(monkeypatch, map_user)))["user"]
    # an identity without claims keeps the provider's
    assert user == {"sub": "user-ada", "scopes": ["admin", "ops"], "claims": {"sub": "ada", "groups": ["ops"]}}

    for refuse in (lambda request, claims, tokens: None, lambda request, claims, tokens: False):
        refused = on_login_result(monkeypatch, refuse)
        assert (refused.status, refused.body) == (403, b"login refused")
        assert "user" not in Sessions("secret").loads(set_cookie(refused))
