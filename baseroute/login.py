"""Browser login through an OAuth 2.0 or OpenID Connect provider: the authorization code flow with PKCE."""

import base64
import hashlib
import hmac
import inspect
import secrets
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Annotated, Any, Literal
from urllib.parse import urlencode

from ._threads import call_sync
from .auth import OAuthBearer, fetch_json
from .connection import Connection, Identity
from .exceptions import BadRequest, Forbidden, ServiceUnavailable, Unauthorized
from .middleware import Middleware
from .params import Query
from .requests import Request
from .responses import RedirectResponse
from .router import Router

__all__ = ("OAuthLogin",)

# a token this close to expiry is refreshed before use
_REFRESH_MARGIN_SECONDS = 30

OnLogin = Callable[[Request, dict[str, Any], Mapping[str, Any]], "Identity | bool | None | Awaitable[Identity | bool | None]"]


def _safe_next(target: str, root_path: str = "") -> str:
    """Allow only paths on this site, so the login page cannot redirect to another one. Anything else is the app's root."""
    return target if target.startswith("/") and not target.startswith("//") and "\\" not in target else f"{root_path}/"


class _LoginRequired(Middleware):
    def __init__(self, login: "OAuthLogin"):
        self.login = login

    def _identify(self, conn: Connection) -> bool:
        user = conn.session.get("user")
        if user is None:
            return False
        conn.identity = Identity(user["sub"], frozenset(user["scopes"]), user["claims"], scheme="session")
        return True

    async def http(self, request, call_next):
        if not self._identify(request):
            if request.method in ("GET", "HEAD") and "text/html" in (request.headers.get("accept") or ""):
                target = request.path + (f"?{request.url.query}" if request.url.query else "")
                return RedirectResponse(f"{request.root_path}{self.login.login_path}?{urlencode({'next': target})}", 303)
            raise Unauthorized()
        return await call_next(request)

    async def websocket(self, ws, call_next):
        if not self._identify(ws):
            raise Unauthorized()
        await call_next(ws)


class OAuthLogin:
    """Log users in with the OAuth 2.0 authorization code flow and PKCE, keeping who they are in the session.

    `router` serves `<prefix><login_path>`, `<prefix><callback_path>`, and `<prefix><logout_path>`; include it in a router
    that has `Sessions` middleware, without an extra prefix. Protect routes with `required()`.

    `on_login(request, claims, tokens)`, sync or async, decides who a user is once the provider has vouched for them:
    it returns an `Identity` to store instead of the provider's subject and claims, `True` to keep them, or a false
    value to refuse the login with 403.

    With `issuer`, endpoints come from the provider's OpenID Connect discovery document and the ID token is checked.
    Providers without OpenID Connect need `authorization_url`, `token_url`, and `userinfo_url`.
    """

    def __init__(
        self,
        *,
        client_id: str,
        client_secret: str | None = None,
        issuer: str | None = None,
        metadata_url: str | None = None,
        authorization_url: str | None = None,
        token_url: str | None = None,
        userinfo_url: str | None = None,
        jwks_url: str | None = None,
        scopes: Sequence[str] = ("openid", "profile", "email"),
        redirect_uri: str | None = None,
        prefix: str = "/auth",
        login_path: str = "/login",
        callback_path: str = "/callback",
        logout_path: str = "/logout",
        on_login: OnLogin | None = None,
        after_logout: str = "/",
        token_auth: Literal["client_secret_basic", "client_secret_post"] = "client_secret_basic",
        algorithms: Sequence[str] = ("RS256",),
        timeout: float = 5,
    ):
        if issuer is None and (authorization_url is None or token_url is None):
            raise TypeError("pass issuer, or authorization_url and token_url")
        self.client_id = client_id
        self.client_secret = client_secret
        self.issuer = issuer
        self.metadata_url = metadata_url or (f"{issuer.rstrip('/')}/.well-known/openid-configuration" if issuer else None)
        self._overrides = {
            "authorization_endpoint": authorization_url,
            "token_endpoint": token_url,
            "userinfo_endpoint": userinfo_url,
            "jwks_uri": jwks_url,
        }
        self._endpoints_cache: dict[str, Any] | None = None
        self._id_tokens: OAuthBearer | None = None
        self.scopes = list(scopes)
        self.redirect_uri = redirect_uri
        self.prefix = prefix.rstrip("/")
        self.paths = {"login": login_path, "callback": callback_path, "logout": logout_path}
        for name, path in self.paths.items():
            if not path.startswith("/"):
                raise ValueError(f"{name}_path must start with /, not {path!r}")
        self.login_path = f"{self.prefix}{login_path}"
        self.on_login = on_login
        self.after_logout = after_logout
        self.token_auth = token_auth
        self.algorithms = list(algorithms)
        self.timeout = timeout
        self.router = self._router()

    def required(self) -> Middleware:
        """Middleware setting `identity` from the logged-in user.

        Without a user, browser page loads (GET or HEAD accepting `text/html`) are redirected to the login page and
        come back afterwards; other requests and websockets get 401.
        """
        return _LoginRequired(self)

    async def access_token(self, request: Request) -> str | None:
        """The logged-in user's access token, refreshed first if it is about to expire. `None` without a login."""
        tokens = request.session.get("tokens")
        if not tokens:
            return None
        expires_at = tokens.get("expires_at")
        if expires_at is not None and expires_at - _REFRESH_MARGIN_SECONDS < time.time() and tokens.get("refresh_token"):
            refreshed = await self._token_request({"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"]})
            tokens = self._token_record(refreshed, previous=tokens)
            request.session["tokens"] = tokens
        return tokens["access_token"]

    async def _endpoints(self) -> dict[str, Any]:
        if self._endpoints_cache is None:
            endpoints: dict[str, Any] = {}
            if self.metadata_url is not None:
                status, endpoints = await fetch_json("GET", self.metadata_url, timeout=self.timeout)
                if status >= 400:
                    raise ServiceUnavailable(f"authorization server answered {status}")
            endpoints.update({k: v for k, v in self._overrides.items() if v is not None})
            self._endpoints_cache = endpoints
        return self._endpoints_cache

    def _callback_uri(self, request: Request) -> str:
        return self.redirect_uri or f"{request.url.scheme}://{request.url.netloc}{request.root_path}{self.prefix}{self.paths['callback']}"

    async def _token_request(self, data: dict[str, str]) -> Mapping[str, Any]:
        import httpx2

        endpoints = await self._endpoints()
        auth = None
        if self.client_secret is not None and self.token_auth == "client_secret_basic":
            auth = httpx2.BasicAuth(self.client_id, self.client_secret)
        else:
            data = {**data, "client_id": self.client_id} | ({"client_secret": self.client_secret} if self.client_secret else {})
        status, body = await fetch_json("POST", endpoints["token_endpoint"], timeout=self.timeout, data=data, auth=auth)
        if status >= 500:
            raise ServiceUnavailable(f"authorization server answered {status}")
        if status >= 400 or "access_token" not in body:
            raise Unauthorized(f"token request failed: {body.get('error_description') or body.get('error') or status}")
        return body

    def _token_record(self, tokens: Mapping[str, Any], previous: Mapping[str, Any] | None = None) -> dict[str, Any]:
        expires_in = tokens.get("expires_in")
        return {
            "access_token": tokens["access_token"],
            "refresh_token": tokens.get("refresh_token") or (previous or {}).get("refresh_token"),
            "expires_at": int(time.time()) + int(expires_in) if expires_in is not None else None,
        }

    async def _claims(self, tokens: Mapping[str, Any], nonce: str) -> dict[str, Any]:
        endpoints = await self._endpoints()
        if "id_token" in tokens and self.issuer is not None:
            if self._id_tokens is None:
                self._id_tokens = OAuthBearer(
                    issuer=self.issuer,
                    audience=self.client_id,
                    algorithms=self.algorithms,
                    jwks_url=endpoints.get("jwks_uri"),
                    metadata_url=self.metadata_url,
                    timeout=self.timeout,
                )
            claims = dict(await self._id_tokens.decode(tokens["id_token"]))
            if not hmac.compare_digest(str(claims.get("nonce", "")), nonce):
                raise Unauthorized("ID token nonce does not match")
            return claims
        if endpoints.get("userinfo_endpoint"):
            status, claims = await fetch_json(
                "GET", endpoints["userinfo_endpoint"], timeout=self.timeout, headers={"authorization": f"Bearer {tokens['access_token']}"}
            )
            if status >= 400 or not isinstance(claims, dict):
                raise Unauthorized(f"userinfo request failed: {status}")
            return claims
        raise Unauthorized("the provider returned no ID token and has no userinfo endpoint")

    async def _decide(self, request: Request, claims: dict[str, Any], tokens: Mapping[str, Any]) -> Any:
        on_login: Any = self.on_login
        if inspect.iscoroutinefunction(on_login):
            return await on_login(request, claims, tokens)
        result = await call_sync(on_login, request, claims, tokens)
        return await result if inspect.isawaitable(result) else result

    def _router(self) -> Router:
        router = Router(prefix=self.prefix)

        @router.get(self.paths["login"], include_in_schema=False)
        async def login(request: Request, next_url: Annotated[str, Query(alias="next")] = ""):
            endpoints = await self._endpoints()
            verifier = secrets.token_urlsafe(48)
            pending = {
                "state": secrets.token_urlsafe(24),
                "nonce": secrets.token_urlsafe(24),
                "verifier": verifier,
                "next": _safe_next(next_url, request.root_path),
            }
            request.session["login"] = pending
            challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
            params = {
                "response_type": "code",
                "client_id": self.client_id,
                "redirect_uri": self._callback_uri(request),
                "scope": " ".join(self.scopes),
                "state": pending["state"],
                "nonce": pending["nonce"],
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            }
            url = endpoints["authorization_endpoint"]
            return RedirectResponse(f"{url}{'&' if '?' in url else '?'}{urlencode(params)}", 303)

        @router.get(self.paths["callback"], include_in_schema=False)
        async def callback(request: Request, code: str = "", state: str = "", error: str = "", error_description: str = ""):
            pending = request.session.pop("login", None)
            if error:
                raise Unauthorized(f"login failed: {error_description or error}")
            if pending is None or not code or not hmac.compare_digest(state, pending["state"]):
                raise BadRequest("login state does not match; start the login again")
            tokens = await self._token_request(
                {"grant_type": "authorization_code", "code": code, "redirect_uri": self._callback_uri(request), "code_verifier": pending["verifier"]}
            )
            claims = await self._claims(tokens, pending["nonce"])
            granted = tokens.get("scope")
            user = {
                "sub": str(claims.get("sub", claims.get("id", ""))),
                "scopes": granted.split() if isinstance(granted, str) else self.scopes,
                "claims": claims,
            }
            if self.on_login is not None:
                decision = await self._decide(request, claims, tokens)
                if not decision:
                    raise Forbidden("login refused")
                if isinstance(decision, Identity):
                    user = {"sub": decision.subject, "scopes": sorted(decision.scopes), "claims": dict(decision.claims) or claims}
            request.session["user"] = user
            request.session["tokens"] = self._token_record(tokens)
            return RedirectResponse(pending["next"], 303)

        @router.get(self.paths["logout"], include_in_schema=False)
        def logout(request: Request):
            request.session.clear()
            after = self.after_logout
            # a path is on this app, so behind a proxy it gets the proxy's prefix
            return RedirectResponse(f"{request.root_path}{after}" if after.startswith("/") and not after.startswith("//") else after, 303)

        return router
