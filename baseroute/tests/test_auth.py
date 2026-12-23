import asyncio
import base64
import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

from baseroute import APIKey, BasicAuth, Identity, OAuthBearer, OpenAPI, Request, Router, requires_scopes
from baseroute.tests.test_router import FakeWebSocket, run_ws

SECRET = "x" * 32


def whoami(identity: Identity | None = None):
    return {"subject": identity.subject if identity else None, "scopes": sorted(identity.scopes) if identity else []}


def send(middleware, *, headers=(), query="", route_middleware=()):
    router = Router(middleware=[middleware])
    router.get("/me", middleware=route_middleware)(whoami)
    (route,) = router.compile()[0]
    return asyncio.run(route.dispatch(Request("GET", "/me" + (f"?{query}" if query else ""), headers=headers)))


def hs256(**claims) -> str:
    return jwt.encode({"sub": "alice", "exp": int(time.time()) + 60, **claims}, SECRET, "HS256")


def test_api_key_requires_keys_or_verify():
    with pytest.raises(TypeError):
        APIKey()
    with pytest.raises(TypeError):
        APIKey(["a"], verify=lambda key: True)


def test_api_key_list_and_disabled_sources():
    auth = APIKey(["k"], header=None, authorization=None)
    assert send(auth, query="api_key=k").status == 200
    assert send(auth, headers={"x-api-key": "k"}).status == 401
    response = send(auth, headers={"authorization": "ApiKey k"})
    assert response.status == 401 and "www-authenticate" not in response.headers


def test_api_key_verify_callables():
    def sync_verify(key):
        return {"a": "alice", "b": True, "c": Identity("carol", frozenset({"x"}))}.get(key)

    async def async_verify(key):
        return sync_verify(key)

    for verify in (sync_verify, async_verify):
        auth = APIKey(verify=verify)
        assert send(auth, headers={"x-api-key": "a"}).body == b'{"subject":"alice","scopes":[]}'
        assert send(auth, headers={"x-api-key": "b"}).body == b'{"subject":null,"scopes":[]}'
        assert send(auth, headers={"x-api-key": "c"}).body == b'{"subject":"carol","scopes":["x"]}'
        assert send(auth, headers={"x-api-key": "d"}).status == 401


def test_api_key_optional():
    auth = APIKey(["k"], required=False)
    assert send(auth).status == 200
    assert send(auth, headers={"x-api-key": "wrong"}).status == 401


def test_api_key_websocket():
    router = Router(middleware=[APIKey({"k": "svc"})])

    @router.websocket("/ws")
    async def ws_handler(ws, identity: Identity):
        await ws.send_text(identity.subject)

    ok = FakeWebSocket("/ws?api_key=k")
    run_ws(router, ok)
    assert ok.sent == ["svc"]
    rejected = FakeWebSocket("/ws")
    run_ws(router, rejected)
    assert rejected.events == ["close:1008:missing API key"]


def basic(name: str, password: str) -> dict[str, str]:
    return {"authorization": "Basic " + base64.b64encode(f"{name}:{password}".encode()).decode()}


def test_basic_auth_requires_users_or_verify():
    with pytest.raises(TypeError):
        BasicAuth()
    with pytest.raises(TypeError):
        BasicAuth({"a": "b"}, verify=lambda name, password: True)


def test_basic_auth_users():
    auth = BasicAuth({"alice": "s3cret", "bob": "p:ss wörd"}, realm='my "app"')
    assert send(auth, headers=basic("alice", "s3cret")).body == b'{"subject":"alice","scopes":[]}'
    # a colon belongs to the password, and credentials are UTF-8
    assert send(auth, headers=basic("bob", "p:ss wörd")).status == 200
    assert send(auth, headers={"authorization": "basic " + basic("alice", "s3cret")["authorization"][6:]}).status == 200
    for headers in ({}, basic("alice", "wrong"), basic("carol", "s3cret"), basic("", ""), {"authorization": "Bearer x"}):
        response = send(auth, headers=headers)
        assert response.status == 401
        assert response.headers["www-authenticate"] == 'Basic realm="my \\"app\\"", charset="UTF-8"'
    for value in ("Basic !!!", "Basic " + base64.b64encode(b"no-colon").decode(), "Basic " + base64.b64encode(b"\xff:x").decode()):
        response = send(auth, headers={"authorization": value})
        assert (response.status, response.body) == (401, b"malformed Basic credentials")


def test_basic_auth_verify_callables():
    def sync_verify(name, password):
        if password != "pw":
            return None
        return {"a": True, "b": "bee", "c": Identity("carol", frozenset({"x"}))}.get(name)

    async def async_verify(name, password):
        return sync_verify(name, password)

    for verify in (sync_verify, async_verify):
        auth = BasicAuth(verify=verify)
        assert send(auth, headers=basic("a", "pw")).body == b'{"subject":"a","scopes":[]}'
        assert send(auth, headers=basic("b", "pw")).body == b'{"subject":"bee","scopes":[]}'
        assert send(auth, headers=basic("c", "pw")).body == b'{"subject":"carol","scopes":["x"]}'
        assert send(auth, headers=basic("a", "no")).status == 401


def test_basic_auth_optional_and_websocket():
    auth = BasicAuth({"alice": "pw"}, required=False)
    assert send(auth).body == b'{"subject":null,"scopes":[]}'
    assert send(auth, headers=basic("alice", "no")).status == 401
    router = Router(middleware=[BasicAuth({"alice": "pw"})])

    @router.websocket("/ws")
    async def ws_handler(ws, identity: Identity):
        await ws.send_text(identity.subject)

    ok = FakeWebSocket("/ws", headers=basic("alice", "pw"))
    run_ws(router, ok)
    assert ok.sent == ["alice"]
    rejected = FakeWebSocket("/ws")
    run_ws(router, rejected)
    assert rejected.events == ["close:1008:missing Basic credentials"]


def test_bearer_static_key():
    auth = OAuthBearer(key=SECRET, algorithms=["HS256"], audience="api", issuer="https://idp")
    good = hs256(aud="api", iss="https://idp", scope="read write")
    assert send(auth, headers={"authorization": f"Bearer {good}"}).body == b'{"subject":"alice","scopes":["read","write"]}'
    for bad in (hs256(aud="other", iss="https://idp"), hs256(aud="api", iss="https://other"), hs256(aud="api", iss="https://idp", exp=1)):
        response = send(auth, headers={"authorization": f"Bearer {bad}"})
        assert response.status == 401
        assert response.headers["www-authenticate"].startswith('Bearer error="invalid_token"')
    no_exp = jwt.encode({"sub": "a", "aud": "api", "iss": "https://idp"}, SECRET, "HS256")
    assert send(auth, headers={"authorization": f"Bearer {no_exp}"}).status == 401
    assert send(auth).headers["www-authenticate"] == "Bearer"


def test_bearer_rejects_other_algorithms():
    auth = OAuthBearer(key=SECRET, algorithms=["RS256"])
    assert send(auth, headers={"authorization": f"Bearer {hs256()}"}).status == 401


def test_bearer_scp_claim_and_optional():
    auth = OAuthBearer(key=SECRET, algorithms=["HS256"], required=False)
    assert send(auth).body == b'{"subject":null,"scopes":[]}'
    token = hs256(scp=["a", "b"])
    assert send(auth, headers={"authorization": f"Bearer {token}"}).body == b'{"subject":"alice","scopes":["a","b"]}'


def test_bearer_needs_a_key_source():
    with pytest.raises(TypeError):
        OAuthBearer()


def test_jwks_refetch_on_unknown_key(monkeypatch):
    keys = {name: rsa.generate_private_key(public_exponent=65537, key_size=2048) for name in ("one", "two")}
    published = ["one"]
    fetched = []

    async def fake_request(self, method, url, **kwargs):
        fetched.append(url)
        if url.endswith("openid-configuration"):
            return {"jwks_uri": "https://idp/jwks"}
        return {"keys": [{**RSAAlgorithm.to_jwk(keys[k].public_key(), as_dict=True), "kid": k, "alg": "RS256"} for k in published]}

    monkeypatch.setattr(OAuthBearer, "_request", fake_request)
    auth = OAuthBearer(issuer="https://idp")

    def token(kid):
        return jwt.encode({"sub": kid, "iss": "https://idp", "exp": int(time.time()) + 60}, keys[kid], "RS256", headers={"kid": kid})

    assert send(auth, headers={"authorization": f"Bearer {token('one')}"}).status == 200
    assert fetched == ["https://idp/.well-known/openid-configuration", "https://idp/jwks"]
    published.append("two")
    # a new key id within the refetch interval is rejected without asking the server again
    assert send(auth, headers={"authorization": f"Bearer {token('two')}"}).status == 401
    assert len(fetched) == 2
    auth._keys_fetched -= 60
    assert send(auth, headers={"authorization": f"Bearer {token('two')}"}).status == 200
    assert fetched[2:] == ["https://idp/jwks"]


def test_unreachable_server_gives_503():
    auth = OAuthBearer(jwks_url="http://127.0.0.1:9/jwks", timeout=1)
    token = jwt.encode({"sub": "a", "exp": int(time.time()) + 60}, SECRET, "HS256", headers={"kid": "k"})
    response = send(auth, headers={"authorization": f"Bearer {token}"})
    assert response.status == 503


def test_introspection_checks_and_cache(monkeypatch):
    calls = []

    async def fake_request(self, method, url, **kwargs):
        token = kwargs["data"]["token"]
        calls.append(token)
        return {
            "good": {"active": True, "sub": "bob", "scope": "read", "aud": ["api", "other"], "exp": time.time() + 60},
            "wrong-aud": {"active": True, "sub": "bob", "aud": "other"},
            "wrong-iss": {"active": True, "sub": "bob", "iss": "https://evil"},
        }.get(token, {"active": False})

    monkeypatch.setattr(OAuthBearer, "_request", fake_request)
    auth = OAuthBearer(introspection_url="https://idp/introspect", audience="api", issuer="https://idp", client_id="c")
    assert send(auth, headers={"authorization": "Bearer good"}).status == 200
    assert send(auth, headers={"authorization": "Bearer good"}).status == 200
    assert calls == ["good"]
    for token in ("wrong-aud", "wrong-iss", "inactive"):
        assert send(auth, headers={"authorization": f"Bearer {token}"}).status == 401


def test_requires_scopes():
    auth = OAuthBearer(key=SECRET, algorithms=["HS256"])
    forbidden = send(auth, headers={"authorization": f"Bearer {hs256(scope='read')}"}, route_middleware=[auth.requires("read", "admin")])
    assert forbidden.status == 403
    assert forbidden.headers["www-authenticate"] == 'Bearer error="insufficient_scope", scope="admin read"'
    keyed = send(
        APIKey(verify=lambda key: Identity("svc", frozenset({"read"}))), headers={"x-api-key": "k"}, route_middleware=[requires_scopes("admin")]
    )
    assert keyed.status == 403 and "www-authenticate" not in keyed.headers
    router = Router()
    router.get("/me", middleware=[requires_scopes("read")])(whoami)
    assert asyncio.run(router.compile()[0][0].dispatch(Request("GET", "/me"))).status == 401


def test_openapi_security_schemes():
    oauth = OAuthBearer(issuer="https://idp")
    router = Router()
    router.get("/keys", middleware=[APIKey(["k"], cookie="key", required=False)])(whoami)
    router.get("/bearer", middleware=[oauth, oauth.requires("read")])(whoami)
    router.get("/opaque", middleware=[OAuthBearer(introspection_url="https://idp/i", scheme_name="Opaque")])(whoami)
    router.get("/basic", middleware=[BasicAuth({"a": "b"})])(whoami)
    schema = OpenAPI().schema(router)
    schemes = schema["components"]["securitySchemes"]
    assert schemes["OAuth"] == {"type": "openIdConnect", "openIdConnectUrl": "https://idp/.well-known/openid-configuration"}
    assert schemes["Opaque"] == {"type": "http", "scheme": "bearer"}
    assert schemes["APIKeyCookie"] == {"type": "apiKey", "in": "cookie", "name": "key"}
    assert schemes["APIKeyAuthorization"]["name"] == "Authorization"
    assert schema["paths"]["/bearer"]["get"]["security"] == [{"OAuth": ["read"]}]
    assert schema["paths"]["/keys"]["get"]["security"][-1] == {}
    assert len(schema["paths"]["/keys"]["get"]["security"]) == 5
    assert schemes["BasicAuth"] == {"type": "http", "scheme": "basic"}
    assert schema["paths"]["/basic"]["get"]["security"] == [{"BasicAuth": []}]


def test_key_set_failures(monkeypatch):
    answers = []

    async def fake_request(self, method, url, **kwargs):
        return answers.pop(0)

    monkeypatch.setattr(OAuthBearer, "_request", fake_request)
    token = jwt.encode({"sub": "a", "exp": int(time.time()) + 60}, SECRET, "HS256")
    answers.append({"keys": []})
    assert send(OAuthBearer(jwks_url="https://idp/jwks"), headers={"authorization": f"Bearer {token}"}).status == 503

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    answers.append({"keys": [{**RSAAlgorithm.to_jwk(key.public_key(), as_dict=True), "kid": "only", "alg": "RS256"}]})
    without_kid = jwt.encode({"sub": "a", "exp": int(time.time()) + 60}, key, "RS256")
    assert send(OAuthBearer(jwks_url="https://idp/jwks"), headers={"authorization": f"Bearer {without_kid}"}).status == 200


def test_error_status_from_server(monkeypatch):
    async def fake_fetch(method, url, *, timeout, **kwargs):
        return 500, {}

    monkeypatch.setattr("baseroute.auth.fetch_json", fake_fetch)
    assert send(OAuthBearer(introspection_url="https://idp/i"), headers={"authorization": "Bearer t"}).status == 503


def test_introspection_cache_is_bounded(monkeypatch):
    async def fake_request(self, method, url, **kwargs):
        return {"active": True, "sub": kwargs["data"]["token"]}

    monkeypatch.setattr(OAuthBearer, "_request", fake_request)
    monkeypatch.setattr("baseroute.auth._MAX_CACHED_TOKENS", 2)
    auth = OAuthBearer(introspection_url="https://idp/i")
    for token in ("a", "b", "c"):
        send(auth, headers={"authorization": f"Bearer {token}"})
    assert len(auth._tokens) == 1


def test_openapi_scheme_override_and_scopes_on_websockets():
    custom = {"type": "oauth2", "flows": {"clientCredentials": {"tokenUrl": "https://idp/token", "scopes": {}}}}
    assert OAuthBearer(key=SECRET, openapi_scheme=custom).openapi_security()[0] == {"OAuth": custom}

    router = Router(middleware=[APIKey(verify=lambda key: Identity("svc", frozenset({key})))])

    @router.websocket("/ws", middleware=[requires_scopes("admin")])
    async def ws_handler(ws):
        await ws.send_text("ok")

    admin = FakeWebSocket("/ws?api_key=admin")
    run_ws(router, admin)
    assert admin.sent == ["ok"]
    reader = FakeWebSocket("/ws?api_key=read")
    run_ws(router, reader)
    assert reader.events == ["close:1008:missing scopes: admin"]
