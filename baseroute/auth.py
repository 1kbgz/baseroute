"""Authentication middleware: API keys, HTTP Basic, and OAuth 2.0 bearer tokens."""

import base64
import binascii
import hashlib
import hmac
import inspect
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from typing import Any

from ._threads import call_sync
from .connection import Connection, Identity
from .exceptions import Forbidden, ServiceUnavailable, Unauthorized
from .middleware import Middleware

__all__ = ("APIKey", "BasicAuth", "OAuthBearer", "requires_scopes")

Verify = Callable[[str], "Identity | str | bool | None | Awaitable[Identity | str | bool | None]"]
VerifyPassword = Callable[[str, str], "Identity | str | bool | None | Awaitable[Identity | str | bool | None]"]

# a token naming an unknown key refetches the key set at most this often
_MIN_REFETCH_SECONDS = 30
_MAX_CACHED_TOKENS = 1024


def _digest(value: str) -> bytes:
    return hashlib.sha256(value.encode()).digest()


async def fetch_json(method: str, url: str, *, timeout: float, **kwargs: Any) -> tuple[int, Any]:
    """Send one request with a new httpx2 client and return the status and decoded JSON body.

    A new client per call keeps nothing tied to an event loop between requests. Network errors and bodies that
    are not JSON raise `ServiceUnavailable`.
    """
    import httpx2

    try:
        async with httpx2.AsyncClient(timeout=timeout, headers={"accept": "application/json"}) as client:
            response = await client.request(method, url, **kwargs)
            return response.status_code, response.json()
    except (httpx2.HTTPError, ValueError) as e:
        raise ServiceUnavailable(f"authorization server unavailable: {e}") from None


def _quote(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


class APIKey(Middleware):
    """Authenticate requests and websockets by API key.

    The key is read from the first source present: `Authorization: <authorization> <key>`, the `header`, the
    `query` parameter, then the `cookie`. Set a source to None to turn it off.

    Pass `keys`, either an iterable of valid keys or a mapping of key to subject, or a `verify` callable. `verify`
    receives the key and returns an `Identity`, a subject string, `True` for a valid key without a subject, or a
    false value for an invalid key; it may be async. A sync `verify` runs like a sync handler: in a worker thread,
    except on WSGI frameworks.
    """

    def __init__(
        self,
        keys: Iterable[str] | Mapping[str, str] = (),
        *,
        verify: Verify | None = None,
        header: str | None = "x-api-key",
        query: str | None = "api_key",
        cookie: str | None = None,
        authorization: str | None = "ApiKey",
        required: bool = True,
        scheme_name: str = "APIKey",
    ):
        subjects = dict(keys) if isinstance(keys, Mapping) else dict.fromkeys(keys)
        if bool(subjects) == (verify is not None):
            raise TypeError("pass either keys or verify")
        # look keys up by digest, so lookup time does not depend on how much of a guessed key is right
        self._subjects = {_digest(k): v for k, v in subjects.items()}
        self.verify = verify
        self.header = header
        self.query = query
        self.cookie = cookie
        self.authorization = authorization
        self.required = required
        self.scheme_name = scheme_name

    def _key(self, conn: Connection) -> str | None:
        if self.authorization:
            scheme, _, value = (conn.headers.get("authorization") or "").partition(" ")
            if scheme.lower() == self.authorization.lower() and value.strip():
                return value.strip()
        if self.header and conn.headers.get(self.header):
            return conn.headers[self.header]
        if self.query and conn.query.get(self.query):
            return conn.query[self.query]
        if self.cookie and conn.cookies.get(self.cookie):
            return conn.cookies[self.cookie]
        return None

    async def _identity(self, key: str) -> Identity | None:
        if self.verify is None:
            digest = _digest(key)
            return Identity(self._subjects[digest], scheme="apiKey") if digest in self._subjects else None
        result = self.verify(key) if inspect.iscoroutinefunction(self.verify) else await call_sync(self.verify, key)
        if inspect.isawaitable(result):
            result = await result
        if isinstance(result, Identity):
            return result
        if not result:
            return None
        return Identity(result if isinstance(result, str) else None, scheme="apiKey")

    def _challenge(self) -> dict[str, str] | None:
        return {"www-authenticate": self.authorization} if self.authorization else None

    async def authenticate(self, conn: Connection) -> None:
        """Set `conn.identity` from the API key, or raise `Unauthorized`."""
        key = self._key(conn)
        if key is None:
            if self.required:
                raise Unauthorized("missing API key", headers=self._challenge())
            return
        identity = await self._identity(key)
        if identity is None:
            raise Unauthorized("invalid API key", headers=self._challenge())
        conn.identity = identity

    async def http(self, request, call_next):
        await self.authenticate(request)
        return await call_next(request)

    async def websocket(self, ws, call_next):
        await self.authenticate(ws)
        await call_next(ws)

    def openapi_security(self) -> tuple[dict[str, Any], list[dict[str, list[str]]]]:
        schemes: dict[str, Any] = {}
        if self.authorization:
            schemes[f"{self.scheme_name}Authorization"] = {
                "type": "apiKey",
                "in": "header",
                "name": "Authorization",
                "description": f"Send `{self.authorization} <key>`.",
            }
        for location, name in (("header", self.header), ("query", self.query), ("cookie", self.cookie)):
            if name:
                schemes[f"{self.scheme_name}{location.title()}"] = {"type": "apiKey", "in": location, "name": name}
        return schemes, [{name: []} for name in schemes] + ([] if self.required else [{}])


class BasicAuth(Middleware):
    """Authenticate requests and websockets with HTTP Basic credentials (RFC 7617) in the `Authorization` header.

    Pass `users`, a mapping of user name to password, or a `verify` callable. `verify` receives the user name and
    password and returns an `Identity`, a subject string, `True` to use the user name as the subject, or a false
    value to refuse them; it may be async. A sync `verify` runs like a sync handler: in a worker thread, except on
    WSGI frameworks. Credentials are decoded as UTF-8. A refusal is a 401 with `WWW-Authenticate: Basic`, which
    makes browsers ask for a user name and password.
    """

    def __init__(
        self,
        users: Mapping[str, str] | None = None,
        *,
        verify: VerifyPassword | None = None,
        realm: str = "baseroute",
        required: bool = True,
        scheme_name: str = "BasicAuth",
    ):
        if (users is None) == (verify is None):
            raise TypeError("pass either users or verify")
        self._passwords = {name: _digest(password) for name, password in (users or {}).items()}
        self.verify = verify
        self.realm = realm
        self.required = required
        self.scheme_name = scheme_name

    def _credentials(self, conn: Connection) -> tuple[str, str] | None:
        scheme, _, value = (conn.headers.get("authorization") or "").partition(" ")
        if scheme.lower() != "basic":
            return None
        try:
            name, sep, password = base64.b64decode(value.strip(), validate=True).decode().partition(":")
        except (binascii.Error, UnicodeDecodeError):
            raise Unauthorized("malformed Basic credentials", headers=self._challenge()) from None
        if not sep:
            raise Unauthorized("malformed Basic credentials", headers=self._challenge())
        return name, password

    async def _identity(self, name: str, password: str) -> Identity | None:
        if self.verify is None:
            expected = self._passwords.get(name)
            # compare digests, so the time taken does not depend on how much of a guessed password is right
            valid = hmac.compare_digest(_digest(password), expected if expected is not None else _digest(""))
            return Identity(name, scheme="basic") if expected is not None and valid else None
        if inspect.iscoroutinefunction(self.verify):
            result = await self.verify(name, password)
        else:
            result = await call_sync(self.verify, name, password)
            if inspect.isawaitable(result):
                result = await result
        if isinstance(result, Identity):
            return result
        if not result:
            return None
        return Identity(result if isinstance(result, str) else name, scheme="basic")

    def _challenge(self) -> dict[str, str]:
        return {"www-authenticate": f'Basic realm={_quote(self.realm)}, charset="UTF-8"'}

    async def authenticate(self, conn: Connection) -> None:
        """Set `conn.identity` from the Basic credentials, or raise `Unauthorized`."""
        credentials = self._credentials(conn)
        if credentials is None:
            if self.required:
                raise Unauthorized("missing Basic credentials", headers=self._challenge())
            return
        identity = await self._identity(*credentials)
        if identity is None:
            raise Unauthorized("invalid user name or password", headers=self._challenge())
        conn.identity = identity

    async def http(self, request, call_next):
        await self.authenticate(request)
        return await call_next(request)

    async def websocket(self, ws, call_next):
        await self.authenticate(ws)
        await call_next(ws)

    def openapi_security(self) -> tuple[dict[str, Any], list[dict[str, list[str]]]]:
        return {self.scheme_name: {"type": "http", "scheme": "basic"}}, [{self.scheme_name: []}] + ([] if self.required else [{}])


class OAuthBearer(Middleware):
    """Authenticate requests and websockets with OAuth 2.0 bearer tokens (RFC 6750).

    JWT access tokens are checked against `key`, or against the key set at `jwks_url`. With only `issuer` given,
    the key set is found through the issuer's OpenID Connect discovery document. With `introspection_url`, tokens
    are opaque and checked by the authorization server (RFC 7662), authenticating with `client_id` and
    `client_secret`.

    Websockets can also send the token in the `websocket_query` query parameter, because browsers cannot set
    headers on a websocket. Needs the `oauth` extra (PyJWT and httpx2).
    """

    def __init__(
        self,
        *,
        issuer: str | None = None,
        audience: str | Sequence[str] | None = None,
        key: Any = None,
        algorithms: Sequence[str] = ("RS256",),
        jwks_url: str | None = None,
        metadata_url: str | None = None,
        introspection_url: str | None = None,
        client_id: str | None = None,
        client_secret: str | None = None,
        required: bool = True,
        leeway: float = 30,
        cache_seconds: float = 300,
        timeout: float = 5,
        websocket_query: str | None = "access_token",
        scheme_name: str = "OAuth",
        openapi_scheme: Mapping[str, Any] | None = None,
    ):
        if key is None and jwks_url is None and issuer is None and introspection_url is None:
            raise TypeError("pass key, jwks_url, issuer, or introspection_url")
        self.issuer = issuer
        self.audience = audience
        self.key = key
        self.algorithms = list(algorithms)
        self.jwks_url = jwks_url
        self.metadata_url = metadata_url or (f"{issuer.rstrip('/')}/.well-known/openid-configuration" if issuer else None)
        self.introspection_url = introspection_url
        self.client_id = client_id
        self.client_secret = client_secret
        self.required = required
        self.leeway = leeway
        self.cache_seconds = cache_seconds
        self.timeout = timeout
        self.websocket_query = websocket_query
        self.scheme_name = scheme_name
        self.openapi_scheme = openapi_scheme
        # caches hold plain data, never clients: WSGI backends run each request in a new event loop
        self._keys: dict[str | None, Any] = {}
        self._keys_fetched = float("-inf")
        self._tokens: dict[bytes, tuple[float, Identity]] = {}

    def requires(self, *scopes: str) -> Middleware:
        """Route middleware requiring every scope in `scopes`, listed under this scheme in the API docs."""
        return requires_scopes(*scopes, scheme=self.scheme_name)

    async def _request(self, method: str, url: str, **kwargs: Any) -> Any:
        status, body = await fetch_json(method, url, timeout=self.timeout, **kwargs)
        if status >= 400:
            raise ServiceUnavailable(f"authorization server answered {status}")
        return body

    async def _jwks_url(self) -> str:
        if self.jwks_url is None:
            # the constructor requires key, jwks_url, or issuer before tokens are decoded, so issuer gives metadata_url
            assert self.metadata_url is not None
            metadata = await self._request("GET", self.metadata_url)
            self.jwks_url = metadata["jwks_uri"]
        return self.jwks_url

    async def _signing_key(self, token: str) -> Any:
        import jwt

        if self.key is not None:
            return self.key
        kid = jwt.get_unverified_header(token).get("kid")
        age = time.monotonic() - self._keys_fetched
        if age > self.cache_seconds or (kid not in self._keys and age > _MIN_REFETCH_SECONDS):
            try:
                key_set = jwt.PyJWKSet.from_dict(await self._request("GET", await self._jwks_url()))
            except jwt.PyJWKSetError as e:
                raise ServiceUnavailable(f"no usable signing keys: {e}") from None
            self._keys = {k.key_id: k for k in key_set.keys}
            self._keys_fetched = time.monotonic()
        if kid is None and len(self._keys) == 1:
            return next(iter(self._keys.values()))
        if kid not in self._keys:
            raise jwt.InvalidTokenError("unknown signing key")
        return self._keys[kid]

    async def decode(self, token: str) -> Mapping[str, Any]:
        """Check a JWT's signature, algorithm, expiry, issuer, and audience, and return its claims.

        Raises `Unauthorized` with an `invalid_token` challenge when a check fails.
        """
        import jwt

        try:
            return jwt.decode(
                token,
                await self._signing_key(token),
                algorithms=self.algorithms,
                audience=self.audience,
                issuer=self.issuer,
                leeway=self.leeway,
                options={"require": ["exp"]},
            )
        except jwt.PyJWTError as e:
            raise self._invalid(str(e)) from None

    async def _introspect(self, token: str, url: str) -> Mapping[str, Any]:
        import httpx2

        auth = httpx2.BasicAuth(self.client_id, self.client_secret or "") if self.client_id else None
        claims = await self._request("POST", url, data={"token": token, "token_type_hint": "access_token"}, auth=auth)
        if not claims.get("active"):
            raise self._invalid("token is not active")
        if self.issuer is not None and claims.get("iss", self.issuer) != self.issuer:
            raise self._invalid("wrong issuer")
        if self.audience is not None:
            expected = {self.audience} if isinstance(self.audience, str) else set(self.audience)
            audience = claims.get("aud")
            if audience is not None and not expected & ({audience} if isinstance(audience, str) else set(audience)):
                raise self._invalid("wrong audience")
        return claims

    async def _identity(self, token: str) -> Identity:
        digest = _digest(token)
        cached = self._tokens.get(digest)
        if cached is not None and cached[0] > time.time():
            return cached[1]
        claims = await self._introspect(token, self.introspection_url) if self.introspection_url else await self.decode(token)
        scope = claims.get("scope", claims.get("scp", ""))
        scopes = frozenset(scope.split() if isinstance(scope, str) else scope)
        identity = Identity(claims.get("sub"), scopes, dict(claims), scheme="bearer")
        if self.introspection_url:
            if len(self._tokens) >= _MAX_CACHED_TOKENS:
                self._tokens.clear()
            self._tokens[digest] = (min(claims.get("exp", float("inf")), time.time() + self.cache_seconds), identity)
        return identity

    def _invalid(self, description: str) -> Unauthorized:
        return Unauthorized(description, headers={"www-authenticate": f'Bearer error="invalid_token", error_description={_quote(description)}'})

    def _token(self, conn: Connection, websocket: bool) -> str | None:
        scheme, _, value = (conn.headers.get("authorization") or "").partition(" ")
        if scheme.lower() == "bearer" and value.strip():
            return value.strip()
        if websocket and self.websocket_query:
            return conn.query.get(self.websocket_query) or None
        return None

    async def authenticate(self, conn: Connection, *, websocket: bool = False) -> None:
        """Set `conn.identity` from the bearer token, or raise `Unauthorized`."""
        token = self._token(conn, websocket)
        if token is None:
            if self.required:
                raise Unauthorized("missing bearer token", headers={"www-authenticate": "Bearer"})
            return
        conn.identity = await self._identity(token)

    async def http(self, request, call_next):
        await self.authenticate(request)
        return await call_next(request)

    async def websocket(self, ws, call_next):
        await self.authenticate(ws, websocket=True)
        await call_next(ws)

    def openapi_security(self) -> tuple[dict[str, Any], list[dict[str, list[str]]]]:
        if self.openapi_scheme is not None:
            scheme = dict(self.openapi_scheme)
        elif self.metadata_url and self.issuer:
            scheme = {"type": "openIdConnect", "openIdConnectUrl": self.metadata_url}
        else:
            scheme = {"type": "http", "scheme": "bearer"} | ({} if self.introspection_url else {"bearerFormat": "JWT"})
        return {self.scheme_name: scheme}, [{self.scheme_name: []}] + ([] if self.required else [{}])


class _RequireScopes(Middleware):
    def __init__(self, scopes: frozenset[str], scheme: str | None):
        self.scopes = scopes
        self.scheme = scheme

    def check(self, conn: Connection) -> None:
        identity = conn.identity
        if identity is None:
            raise Unauthorized()
        missing = self.scopes - identity.scopes
        if missing:
            scope = " ".join(sorted(self.scopes))
            headers = {"www-authenticate": f'Bearer error="insufficient_scope", scope={_quote(scope)}'} if identity.scheme == "bearer" else None
            raise Forbidden(f"missing scopes: {' '.join(sorted(missing))}", headers=headers)

    async def http(self, request, call_next):
        self.check(request)
        return await call_next(request)

    async def websocket(self, ws, call_next):
        self.check(ws)
        await call_next(ws)

    def openapi_security(self) -> tuple[dict[str, Any], list[dict[str, list[str]]]]:
        return ({}, [{self.scheme: sorted(self.scopes)}]) if self.scheme else ({}, [])


def requires_scopes(*scopes: str, scheme: str | None = None) -> Middleware:
    """Middleware that rejects connections whose identity lacks any of `scopes`: 401 without an identity, else 403.

    Place it after the authentication middleware, usually as route middleware. `scheme` names the security scheme
    under which the API docs list the scopes; `OAuthBearer.requires` fills it in.
    """
    return _RequireScopes(frozenset(scopes), scheme)
