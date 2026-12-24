# Sessions and browser login

These guides show how to keep data for a visitor between requests and how to sign users in through an OAuth or OpenID Connect provider. [Sessions](../reference/authentication.md#sessions) and [OAuthLogin](../reference/authentication.md#oauthlogin) list every parameter.

## How to keep data between requests in a session

Add `Sessions` with a secret, then read and write `request.session` like a dict:

```python
from baseroute import Sessions

site = Router(middleware=[Sessions("replace-with-a-long-random-secret")])


@site.get("/visits")
def visits(request: Request):
    request.session["visits"] = request.session.get("visits", 0) + 1
    return {"visits": request.session["visits"]}


router.include(site)
```

The session is stored in a signed cookie, so it must be JSON-serializable and small (browsers cap a cookie at about 4 KB). Clients can read it but not change it, so do not put secrets in it. Load the secret from your configuration; changing it logs everyone out. Pass `secure=True` when the site is served over HTTPS.

## How to keep sessions on the server

Pass a `store` to `Sessions`. The cookie then holds only a signed session id, and the session data stays on the server, so it can be larger than a cookie, clients cannot read it, and you can end a session by deleting it:

```python
from baseroute import MemorySessionStore, Sessions

store = MemorySessionStore()
site = Router(middleware=[Sessions("replace-with-a-long-random-secret", store=store)])
```

`MemorySessionStore` lives in one process, so with several server processes each has its own sessions. To share sessions between processes or keep them across restarts, write a class with async `load`, `save`, and `delete` methods over your own storage:

```python
import json


class RedisSessionStore:
    def __init__(self, redis):  # a redis.asyncio client
        self.redis = redis

    async def load(self, session_id: str) -> dict | None:
        data = await self.redis.get(f"session:{session_id}")
        return json.loads(data) if data else None

    async def save(self, session_id: str, data: dict, max_age: int | None) -> None:
        await self.redis.set(f"session:{session_id}", json.dumps(data), ex=max_age)

    async def delete(self, session_id: str) -> None:
        await self.redis.delete(f"session:{session_id}")
```

## How to log users in with an OpenID Connect provider

Install the `oauth` extra, register your app with the provider, and use `https://<your site>/auth/callback` as the redirect URI. Then include the login routes in a router with `Sessions`, and protect pages with `login.required()`:

```python
from baseroute import HTMLResponse, Identity, OAuthLogin, Sessions

login = OAuthLogin(
    issuer="https://accounts.example.com",
    client_id="your-client-id",
    client_secret="your-client-secret",
)
web = Router(middleware=[Sessions("replace-with-a-long-random-secret", secure=True)])
web.include(login.router)

account = Router(prefix="/account", middleware=[login.required()])


@account.get("/")
def account_page(identity: Identity):
    return HTMLResponse(f"<p>Signed in as {identity.claims.get('email')}</p><a href='/auth/logout'>Sign out</a>")


web.include(account)
router.include(web)
```

A browser that opens `/account` without being signed in is sent to the provider and comes back to `/account` afterwards. Requests from scripts and API clients get 401 instead. Link to `/auth/login?next=/somewhere` to start a login yourself, and to `/auth/logout` to end one.

If your app runs behind a proxy that changes the host or scheme, pass `redirect_uri=` with the exact URL registered with the provider. A path prefix given to the server as its root path is added for you; see [How to run behind a proxy that serves the app under a path](frameworks.md#how-to-run-behind-a-proxy-that-serves-the-app-under-a-path).

## How to decide who may sign in, and as whom

Pass `on_login` to `OAuthLogin`. It runs after the provider has vouched for the user, with the request, the provider's claims, and the token response. Return `True` to let the user in as the provider describes them, an `Identity` to sign them in as one of your own users, or `None` to refuse with 403:

```python
from baseroute import Identity, OAuthLogin


async def map_user(request, claims: dict, tokens) -> Identity | None:
    if "staff" not in claims.get("groups", []):
        return None
    user = await users_table.find_or_create(claims["sub"])  # your own storage
    return Identity(user.id, frozenset(user.roles))


login = OAuthLogin(issuer="https://accounts.example.com", client_id="your-client-id", client_secret="your-client-secret", on_login=map_user)
```

`identity.subject` and `identity.scopes` on protected routes are then your user's id and roles. To serve the login routes at other paths, such as `/login` and `/login/callback`, pass `prefix=""`, `login_path="/login"`, and `callback_path="/login/callback"`, and register the callback URL with the provider.

## How to log users in with an OAuth provider without OpenID Connect

Some providers, such as GitHub, support OAuth 2.0 but not OpenID Connect discovery or ID tokens. Give the endpoints directly, along with a userinfo URL that returns the signed-in user:

```python
github = OAuthLogin(
    client_id="your-client-id",
    client_secret="your-client-secret",
    authorization_url="https://github.com/login/oauth/authorize",
    token_url="https://github.com/login/oauth/access_token",
    userinfo_url="https://api.github.com/user",
    scopes=["read:user"],
    token_auth="client_secret_post",
)
```

The identity's claims are the userinfo response. Its subject is the `sub` field, or `id` when there is no `sub`.

## How to call an API with the signed-in user's token

Await `login.access_token(request)` in an async handler. It returns the user's access token, refreshing it first when it is about to expire and the provider issued a refresh token:

```python
import httpx2


@account.get("/repos")
async def repos(request: Request):
    token = await login.access_token(request)
    async with httpx2.AsyncClient() as client:
        response = await client.get("https://api.example.com/repos", headers={"authorization": f"Bearer {token}"})
    return response.json()
```
