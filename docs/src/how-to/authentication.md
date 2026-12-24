# Authentication

These guides show how to protect routes with API keys, passwords, OAuth 2.0 access tokens, or your own check, and how to read who made the request. [Authentication](../reference/authentication.md) lists every parameter and response. For sessions and signing users in from a browser, see [Sessions and browser login](sessions.md).

## How to require an API key

Add `APIKey` to the router that holds the protected routes. Map each key to the subject it identifies:

```python
from baseroute import APIKey, Identity

service = Router(prefix="/service", middleware=[APIKey({"k3y-for-billing": "billing", "k3y-for-search": "search"})])


@service.get("/whoami")
def service_whoami(identity: Identity):
    return {"caller": identity.subject}


router.include(service)
```

Clients send the key as `Authorization: ApiKey <key>`, in the `x-api-key` header, or in the `api_key` query parameter. Requests without a valid key get 401. To change where the key is read, pass `header=`, `query=`, `cookie=`, or `authorization=` with the new name, or `None` to stop reading from that place.

To look keys up somewhere else, such as a database, pass `verify` instead of a key list. It receives the key and returns the subject, an `Identity`, or `None` for an unknown key, and it may be async:

```python
async def lookup_key(key: str) -> Identity | None:
    record = await keys_table.find(key)  # your own storage
    return Identity(record.owner, frozenset(record.scopes)) if record else None


partners = Router(prefix="/partners", middleware=[APIKey(verify=lookup_key)])
```

## How to require a user name and password

Add `BasicAuth` with a mapping of user name to password:

```python
from baseroute import BasicAuth, Identity

admin = Router(prefix="/admin", middleware=[BasicAuth({"ops": "correct horse battery staple"}, realm="admin")])


@admin.get("/whoami")
def admin_whoami(identity: Identity):
    return {"user": identity.subject}


router.include(admin)
```

A browser that opens `/admin/whoami` asks for a user name and password. Other clients send `Authorization: Basic <base64 of name:password>`, for example `curl -u ops:'correct horse battery staple'`. Basic credentials are not encrypted, so serve these routes over HTTPS.

To check passwords against your own store, pass `verify`. It receives the user name and password and returns `True`, a subject, an `Identity`, or `None` to refuse them, and it may be async:

```python
async def check_password(name: str, password: str) -> bool:
    record = await users_table.find(name)  # your own storage
    return record is not None and record.password_matches(password)


staff = Router(prefix="/staff", middleware=[BasicAuth(verify=check_password)])
```

## How to accept OAuth 2.0 access tokens

Install the `oauth` extra (`pip install "baseroute[oauth]"`), then add `OAuthBearer` with your authorization server's issuer URL and the audience your API expects:

```python
from baseroute import OAuthBearer

oauth = OAuthBearer(issuer="https://login.example.com", audience="https://api.example.com")
api = Router(prefix="/v1", middleware=[oauth])


@api.get("/profile")
def profile(identity: Identity):
    return {"user": identity.subject, "email": identity.claims.get("email")}
```

Clients send `Authorization: Bearer <token>`. The middleware reads the issuer's OpenID Connect discovery document to find its signing keys, then checks each token's signature, expiry, issuer, and audience. A missing token gets 401 with `WWW-Authenticate: Bearer`, and a token that fails a check gets 401 with `error="invalid_token"`.

If your server does not publish discovery metadata, pass `jwks_url=` instead. For tokens signed with a shared secret, pass `key=` and `algorithms=["HS256"]`.

## How to check opaque tokens with token introspection

If your authorization server issues tokens that are not JWTs, give `OAuthBearer` its introspection endpoint and the credentials your API uses to call it:

```python
oauth = OAuthBearer(
    introspection_url="https://login.example.com/oauth2/introspect",
    client_id="inventory-api",
    client_secret="from-your-secret-store",
    audience="https://api.example.com",
)
```

Each new token is sent to the endpoint once. The answer is cached until the token expires, or for `cache_seconds` (300 by default) if that is sooner.

## How to require scopes on a route

Add `oauth.requires(...)` as route middleware, after `OAuthBearer` has run on the router:

```python
oauth = OAuthBearer(issuer="https://login.example.com", audience="https://api.example.com")
orders = Router(prefix="/orders", middleware=[oauth])


@orders.get("/")
def list_orders():
    return []


@orders.delete("/{order_id:int}", middleware=[oauth.requires("orders:write")])
def cancel_order(order_id: int):
    return None
```

A token without every listed scope gets 403 with `error="insufficient_scope"`, and the API docs list the scope on that route. With API keys or your own middleware, use `requires_scopes("orders:write")` instead; it checks `identity.scopes` whatever set them.

## How to authenticate websockets with a token

Browsers cannot set headers when opening a websocket, so both middleware also read a query parameter on websockets: `?access_token=<token>` for `OAuthBearer` and `?api_key=<key>` for `APIKey`. Put the websocket route behind the same middleware as your HTTP routes:

```python
@api.websocket("/notifications")
async def notifications(ws, identity: Identity):
    await ws.send_json({"hello": identity.subject})
```

A connection that fails the check is closed with code 1008 before it is accepted. Query strings are often written to access logs, so prefer short-lived tokens here.

## How to write your own authentication middleware

When neither API keys nor OAuth fits, subclass `Middleware` so one class checks both HTTP requests and websockets. Set `identity` on the connection, then put the routes on their own router with the middleware:

```python
from baseroute import Identity, Middleware, Unauthorized


class TokenAuth(Middleware):
    async def http(self, request, call_next):
        self.authenticate(request, request.headers.get("authorization"))
        return await call_next(request)

    async def websocket(self, ws, call_next):
        # browsers cannot set headers on websockets, so accept a query parameter too
        self.authenticate(ws, ws.headers.get("authorization") or ws.query.get("token"))
        await call_next(ws)

    def authenticate(self, conn, token):
        if token != "Bearer secret":
            raise Unauthorized()
        conn.identity = Identity(subject="admin", scopes=frozenset({"stats:read"}), scheme="token")


admin = Router(middleware=[TokenAuth()])


@admin.get("/stats")
def stats(identity: Identity):
    return {"user": identity.subject}


router.include(admin, prefix="/admin")
```

A handler parameter annotated `Identity` receives `conn.identity`, and the request gets 401 if no middleware set one. Annotate it `Identity | None = None` to allow anonymous requests. A websocket middleware runs before the connection is accepted, so raising there rejects the handshake.
