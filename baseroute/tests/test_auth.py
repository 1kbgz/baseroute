import asyncio
import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

from baseroute import APIKey, Identity, OAuthBearer, OpenAPI, Request, Router, requires_scopes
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
    schema = OpenAPI().schema(router)
    schemes = schema["components"]["securitySchemes"]
    assert schemes["OAuth"] == {"type": "openIdConnect", "openIdConnectUrl": "https://idp/.well-known/openid-configuration"}
    assert schemes["Opaque"] == {"type": "http", "scheme": "bearer"}
    assert schemes["APIKeyCookie"] == {"type": "apiKey", "in": "cookie", "name": "key"}
    assert schemes["APIKeyAuthorization"]["name"] == "Authorization"
    assert schema["paths"]["/bearer"]["get"]["security"] == [{"OAuth": ["read"]}]
    assert schema["paths"]["/keys"]["get"]["security"][-1] == {}
    assert len(schema["paths"]["/keys"]["get"]["security"]) == 5
