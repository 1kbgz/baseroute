# How-to guides

These guides assume you have a `Router` and know how to apply it to an app (the [tutorial](tutorial.md) covers that). Each section solves one task. The examples start from:

```python
from baseroute import Router

router = Router()
```

For every class and parameter mentioned here, see the [reference](reference.md).

## Reading requests

### How to read path and query parameters

Name a handler parameter after the path parameter or query parameter you want. Annotate it with the type you want, and give a default to make a query parameter optional:

```python
@router.get("/users/{user_id:int}/posts")
def list_posts(user_id: int, page: int = 1, drafts: bool = False, tag: str | None = None):
    return {"user": user_id, "page": page, "drafts": drafts, "tag": tag}
```

A path value that does not match its converter returns 404. A missing required query parameter, or one that fails validation, returns 422 with the errors in the body. With pydantic installed, any type pydantic validates works, including enums, `datetime`, and `Literal`. Without it, `str`, `int`, `float`, `bool`, and enums still work.

To read a repeated key such as `?tag=a&tag=b`, or a query parameter whose name is not a valid Python identifier, use `Query`:

```python
from typing import Annotated

from baseroute import Query


@router.get("/search")
def search(tags: Annotated[list[str], Query(alias="tag")] = [], sort_by: Annotated[str, Query(alias="sort-by")] = "date"):
    return {"tags": tags, "sort": sort_by}
```

### How to read headers and cookies as parameters

Annotate the parameter with `Header()` or `Cookie()`:

```python
from typing import Annotated

from baseroute import Cookie, Header


@router.get("/session")
def session(user_agent: Annotated[str, Header()], session_id: Annotated[str | None, Cookie(alias="session")] = None):
    return {"agent": user_agent, "session": session_id}
```

`Header()` turns underscores into hyphens, so `user_agent` reads the `user-agent` header. Pass `alias` to name the header or cookie directly. Validation works as it does for query parameters.

### How to validate a JSON body

Annotate a parameter with a pydantic model, a dataclass, a `TypedDict`, or a msgspec `Struct`. The body is decoded and validated before the handler runs:

```python
from pydantic import BaseModel, Field


class NewItem(BaseModel):
    name: str
    price: float = Field(gt=0)
    tags: list[str] = []


@router.post("/items")
def create_item(item: NewItem):
    return {"name": item.name, "price": item.price}, 201
```

Invalid JSON, or a body that fails validation, returns 422 with each error's location, such as `["body", "price"]`. Pydantic validates models, dataclasses, and `TypedDict`s; install `baseroute[pydantic]`. msgspec validates `Struct`s; install `baseroute[msgspec]`.

To run your own checks, add pydantic validators with `Annotated`. They run for the body, and for query, header, cookie, and path parameters, also next to a marker such as `Body()` or `Query()`:

```python
from typing import Annotated

from pydantic import AfterValidator, Field


def no_test_items(item: NewItem) -> NewItem:
    if item.name.startswith("test"):
        raise ValueError("test items are not accepted")
    return item


@router.post("/items/checked")
def create_checked_item(item: Annotated[NewItem, AfterValidator(no_test_items)], limit: Annotated[int, Field(gt=0)] = 10):
    return {"name": item.name}
```

A `ValueError` raised by a validator becomes a 422 error at the parameter's location.

For an unvalidated body, annotate the parameter as `dict` or `list`. To read a single value such as a bare number as the body, use `Annotated[int, Body()]`. In an async handler you can also call `await request.json()`, `await request.body()`, or `await request.text()`.

### How to accept form posts and file uploads

Annotate a parameter as `FormData` to receive every field, or as `UploadFile` to receive the file sent under that field name:

```python
from baseroute import FormData, UploadFile


@router.post("/reports")
async def upload_report(form: FormData, report: UploadFile):
    data = await report.read()
    return {"title": form["title"], "filename": report.filename, "bytes": len(data)}
```

This works for both `application/x-www-form-urlencoded` and `multipart/form-data` bodies. If the `report` field is missing or is not a file, the request gets a 422 response. Give the parameter a default of `None` to make it optional. Other content types return 415.

### How to limit the size of forms

By default a form may have 1000 files, 1000 other fields, and fields of up to 1 MiB each. A request over a limit gets a 400 response, and parsing stops at the limit without reading the rest of the body. To change the limits on a route, add a `Form` marker to its `FormData` parameter, or a `File` marker to an `UploadFile` parameter:

```python
from typing import Annotated

from baseroute import File, Form, FormData, UploadFile


@router.post("/contact")
async def contact(form: Annotated[FormData, Form(max_files=0, max_fields=10, max_part_size=16 * 1024)]):
    return {"subject": form["subject"]}


@router.post("/avatar")
async def avatar(image: Annotated[UploadFile, File(max_files=1, max_fields=0)]):
    return {"bytes": image.size}
```

To use the same limits on every route of a router, define the annotation once and use it in each handler:

```python
SmallForm = Annotated[FormData, Form(max_fields=20, max_part_size=64 * 1024)]


@router.post("/feedback")
async def feedback(form: SmallForm): ...
```

In a handler or middleware that reads the form itself, pass the limits to `request.form()`:

```python
form = await request.form(max_fields=20, max_part_size=64 * 1024)
```

The first read parses the form, so its limits are the ones that apply. If middleware calls `request.form()` before the handler runs, the handler's markers have no effect.

The limits do not cap the size of uploaded files, which are written to temporary files as they arrive. To cap the size of a whole request, see [How to limit the size of request bodies](#how-to-limit-the-size-of-request-bodies). On Robyn, the limits are checked after Robyn has read and parsed the whole multipart body.

### How to limit the size of request bodies

Add `MaxBodySize` with the most bytes a body may have. A larger body gets a 413 response:

```python
from baseroute import MaxBodySize

api = Router(prefix="/api", middleware=[MaxBodySize(1024 * 1024)])

uploads = Router(prefix="/uploads", middleware=[MaxBodySize(100 * 1024 * 1024)])
api.include(uploads)
```

Here every route under `/api` accepts bodies up to 1 MiB, and routes under `/api/uploads` up to 100 MiB, since the innermost `MaxBodySize` applies. A body with a `Content-Length` over the limit is refused before it is read, and one without is refused as soon as it goes over.

Quart, Litestar, and Tornado also have limits of their own, of 16 MiB, 10 MB, and 100 MB by default, which apply first. To accept larger bodies there, raise them too: Quart's `MAX_CONTENT_LENGTH` setting, Litestar's `request_max_body_size`, or Tornado's `max_body_size` when starting the server. Tornado and Robyn read the whole body before baseroute sees it, so to protect their memory, use their limits or a proxy in front of the server, for example nginx's `client_max_body_size`.

### How to process a large body without loading it into memory

Iterate over `request.stream()` in an async handler:

```python
from baseroute import Request


@router.post("/ingest")
async def ingest(request: Request):
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
    return {"bytes": total}
```

A body can be streamed once. Robyn reads the whole body before baseroute sees it, so on Robyn the stream yields one chunk.

Tornado rejects bodies larger than its `max_body_size`, 100 MB by default. To accept larger uploads, raise it when starting the server: `app.listen(port, max_body_size=1024**3)`.

### How to read cookies, headers, and the client address

```python
@router.get("/whoami")
def whoami(request: Request):
    return {
        "session": request.cookies.get("session"),
        "agent": request.headers.get("user-agent"),
        "client": request.client.host if request.client else None,
        "url": str(request.url),
    }
```

Header lookups ignore case. `request.client.port` is `None` on frameworks that do not report it. To receive a single header or cookie as a parameter, see [How to read headers and cookies as parameters](#how-to-read-headers-and-cookies-as-parameters).

## Sending responses

### How to set the status code and headers

Return a tuple of `(body, status)` or `(body, status, headers)`, or build a `Response` yourself:

```python
from baseroute import HTTPStatus, JSONResponse


@router.post("/jobs")
def start_job():
    return {"id": 7}, HTTPStatus.ACCEPTED, {"location": "/jobs/7"}


@router.get("/jobs/{job_id:int}")
def get_job(job_id: int):
    return JSONResponse({"id": job_id, "state": "running"}, headers={"cache-control": "no-store"})
```

Returning `None` sends 204 No Content.

### How to set and delete cookies

```python
from baseroute import Response


@router.post("/login")
def login():
    response = Response("signed in")
    response.set_cookie("session", "abc123", httponly=True, secure=True, max_age=3600)
    return response


@router.post("/logout")
def logout():
    response = Response("signed out")
    response.delete_cookie("session")
    return response
```

### How to redirect

```python
from baseroute import RedirectResponse


@router.get("/old-path")
def moved():
    return RedirectResponse("/new-path", status=301)
```

The default status is 307, which keeps the request method.

### How to link to another route

Give the route a `name`, or use its function's name, and build its path or full URL with the router:

```python
from baseroute import RedirectResponse, Request


@router.get("/users/{id:int}", name="user")
def user(id: int):
    return {"id": id}


@router.post("/users")
def create_user(request: Request):
    new_id = 7  # save the user and get their id
    return RedirectResponse(router.url_for(request, "user", id=new_id), status=303)


@router.get("/users")
def list_users():
    return [{"id": 7, "href": router.url_path_for("user", id=7)}]
```

Call these on the router you apply, so the path includes the prefixes of the routers it includes. `url_for` adds the scheme, host, and any proxy path prefix from the request.

### How to send a file

```python
from baseroute import FileResponse


@router.get("/exports/latest")
def latest_export():
    return FileResponse("/var/exports/latest.csv", filename="export.csv")
```

The response always carries the whole file; range and conditional requests are not answered. `filename` makes browsers download it under that name; leave it out to display the file inline. The content type is guessed from the file extension unless you pass `media_type`.

### How to stream a response

Return a `StreamingResponse` wrapping a generator or async generator of `str` or `bytes`:

```python
import asyncio

from baseroute import StreamingResponse


@router.get("/countdown")
def countdown():
    async def numbers():
        for n in range(5, 0, -1):
            yield f"{n}\n"
            await asyncio.sleep(1)

    return StreamingResponse(numbers(), media_type="text/plain")
```

### How to push server-sent events

Return an `EventSourceResponse`. Yield `ServerSentEvent` objects to set the event name, id, or retry interval, or yield plain values to send them as `data` (non-string values are sent as JSON):

```python
from baseroute import EventSourceResponse, ServerSentEvent


@router.get("/progress")
def progress():
    async def events():
        for percent in (25, 50, 75, 100):
            yield {"percent": percent}
            await asyncio.sleep(0.5)
        yield ServerSentEvent("done", event="complete")

    return EventSourceResponse(events())
```

### How to run work after the response is sent

Add a parameter annotated `BackgroundTasks` and queue functions on it. They run once the client has the response, so a slow step such as sending an email does not delay it:

```python
from baseroute import BackgroundTasks


def send_welcome(address: str) -> None:
    ...  # your own mailer


@router.post("/signups")
def sign_up(email: str, tasks: BackgroundTasks):
    tasks.add_task(send_welcome, email)
    return {"status": "pending"}
```

Queued functions can be sync or async, and run in the order they were added. If one raises, the error is logged to the `baseroute` logger and the next one still runs. To attach work to a response you build yourself, set its `background`:

```python
response = PlainTextResponse("accepted", status=202)
response.background = tasks
return response
```

On Quart and Robyn the tasks start alongside sending the response, since neither framework has a hook for after it; the [reference](reference.md#background-tasks) lists each framework.

### How to control what a handler returns

Annotate the return type with a model, or pass `response_model`. The returned value is validated against the model and serialized from it, so fields not in the model are left out:

```python
from pydantic import BaseModel


class Item(BaseModel):
    id: int
    name: str


@router.get("/items/{item_id:int}", response_model=Item)
def read_item(item_id: int):
    return {"id": item_id, "name": "widget", "cost_price": 3.5}
```

The response is `{"id": 1, "name": "widget"}`. A return value that fails validation raises an error, which the framework reports as a 500. Returning a `Response` skips the model.

To change the success status, pass `status`, for example `@router.post("/items", status=201)`. A status returned in a tuple still takes precedence.

## Handling errors

### How to return an error from anywhere in a request

Raise an `HTTPException` subclass from a handler or middleware. A string detail becomes the text body; any other detail is sent as JSON:

```python
from baseroute import NotFound, TooManyRequests

ITEMS = {1: "widget"}


@router.get("/catalog/{item_id:int}")
def get_catalog_item(item_id: int):
    if item_id not in ITEMS:
        raise NotFound({"error": f"no item {item_id}"})
    return {"id": item_id, "name": ITEMS[item_id]}


@router.get("/expensive")
def expensive():
    raise TooManyRequests("slow down", headers={"retry-after": "30"})
```

For a status without a named class, raise `HTTPException(status, detail)`. Middleware outside the raising point still sees the error response, so headers added by middleware are still sent.

### How to turn your own exceptions into responses

Register a handler for the exception class on the router. It receives the request and the exception and returns a response, or anything a route handler may return:

```python
from baseroute import JSONResponse, Request


class OutOfStock(Exception):
    def __init__(self, item: str):
        self.item = item


@router.exception_handler(OutOfStock)
def out_of_stock(request: Request, exc: OutOfStock):
    return JSONResponse({"error": f"{exc.item} is out of stock"}, status=409)


@router.post("/orders")
def place_order(item: str):
    raise OutOfStock(item)
```

The handler also answers subclasses of `OutOfStock`, and covers the routers included in `router` too. A router's own handler for the same class takes precedence.

### How to send browsers to a login page on 401

Register a handler for the status code. It answers every `HTTPException` with that status, including those raised by authentication middleware such as `APIKey` or by a required `Identity` parameter:

```python
from baseroute import RedirectResponse


@router.exception_handler(401)
def to_login(request: Request, exc):
    if "text/html" in request.headers.get("accept", ""):
        return RedirectResponse(f"/login?next={request.url.path}", status=303)
    return exc.to_response()
```

## Authentication

### How to require an API key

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

### How to require a user name and password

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

### How to accept OAuth 2.0 access tokens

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

### How to check opaque tokens with token introspection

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

### How to require scopes on a route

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

### How to authenticate websockets with a token

Browsers cannot set headers when opening a websocket, so both middleware also read a query parameter on websockets: `?access_token=<token>` for `OAuthBearer` and `?api_key=<key>` for `APIKey`. Put the websocket route behind the same middleware as your HTTP routes:

```python
@api.websocket("/notifications")
async def notifications(ws, identity: Identity):
    await ws.send_json({"hello": identity.subject})
```

A connection that fails the check is closed with code 1008 before it is accepted. Query strings are often written to access logs, so prefer short-lived tokens here.

### How to keep data between requests in a session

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

### How to keep sessions on the server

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

### How to log users in with an OpenID Connect provider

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

If your app runs behind a proxy that changes the host or scheme, pass `redirect_uri=` with the exact URL registered with the provider. A path prefix given to the server as its root path is added for you; see [How to run behind a proxy that serves the app under a path](#how-to-run-behind-a-proxy-that-serves-the-app-under-a-path).

### How to decide who may sign in, and as whom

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

### How to log users in with an OAuth provider without OpenID Connect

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

### How to call an API with the signed-in user's token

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

### How to write your own authentication middleware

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

## Middleware

### How to add middleware to a single route

Pass `middleware=` to the route decorator. Route middleware runs inside the router's middleware:

```python
@router.get("/reports/{report_id:int}", middleware=[TokenAuth()])
def get_report(report_id: int, identity: Identity):
    return {"report": report_id, "owner": identity.subject}
```

`websocket` accepts `middleware=` as well.

### How to allow cross-origin requests

Add `CORS` to the router that serves browser clients:

```python
from baseroute import CORS

public_api = Router(
    prefix="/public",
    middleware=[
        CORS(
            ["https://app.example.com"],
            allow_methods=["GET", "POST"],
            allow_headers=["authorization", "content-type"],
            allow_credentials=True,
        )
    ],
)


@public_api.get("/items")
def public_items():
    return [{"id": 1}]


router.include(public_api)
```

baseroute registers an `OPTIONS` route on every path under that router so preflight requests reach `CORS`. Use `["*"]` to allow any origin, method, or header, or `allow_origin_regex=r"https://.*\.example\.com"` to match a pattern.

### How to check websockets with a function

For websocket-only checks, register an async function with `websocket_middleware`:

```python
from baseroute import WebSocketClose, WebSocketException


@router.websocket_middleware
async def same_origin(ws, call_next):
    if ws.headers.get("origin") not in {None, "https://app.example.com"}:
        raise WebSocketException(WebSocketClose.POLICY_VIOLATION, "origin not allowed")
    await call_next(ws)
```

Functions registered with `middleware` run for HTTP requests only.

### How to change every response

```python
import time


@router.middleware
async def timing(request, call_next):
    start = time.perf_counter()
    response = await call_next(request)
    response.headers["server-timing"] = f"app;dur={(time.perf_counter() - start) * 1000:.1f}"
    return response
```

Middleware must be an `async def` or a `Middleware` instance. It may return a `Response` or anything a handler may return.

## Websockets

### How to handle a websocket

```python
from baseroute import WebSocket


@router.websocket("/ws/chat/{room}")
async def chat(ws: WebSocket, room: str, user: str = "anonymous"):
    await ws.send_json({"joined": room, "user": user})
    async for message in ws:
        await ws.send(f"{user}: {message}")
```

The loop ends when the client disconnects. On Quart the handler is cancelled instead, so put cleanup in a `finally` block. Path and query parameters work as they do for HTTP handlers. Robyn does not support path parameters on websocket routes.

### How to reject or close a websocket with a code

Raise `WebSocketException`, or call `close` with a code from `WebSocketClose`:

```python
from baseroute import WebSocketClose, WebSocketException


@router.websocket("/ws/private")
async def private(ws: WebSocket, token: str = ""):
    if token != "secret":
        raise WebSocketException(WebSocketClose.POLICY_VIOLATION, "bad token")
    await ws.send_text("welcome")
    await ws.close(WebSocketClose.GOING_AWAY, "server restarting")
```

Robyn closes the connection without sending a code or reason.

### How to accept a websocket in the handler

Register the route with `accept=False` when the handler should decide whether to accept, or when it hands the connection to code that accepts it itself. Middleware still runs first:

```python
from baseroute import WebSocket, WebSocketClose, WebSocketException


@router.websocket("/ws/feed", accept=False)
async def feed(ws: WebSocket):
    if too_many_clients():
        raise WebSocketException(WebSocketClose.TRY_AGAIN_LATER, "busy")
    await ws.accept()
    await ws.send_text("subscribed")
```

To pass the connection to a library written for one framework, give it `ws.native`. On FastAPI and Starlette that is Starlette's `WebSocket`, not yet accepted:

```python
from starlette.websockets import WebSocket as StarletteWebSocket


async def serve_updates(websocket: StarletteWebSocket):
    # written for Starlette: accepts the connection and talks to it directly
    await websocket.accept()
    await websocket.send_json({"status": "ready"})


@router.websocket("/updates", accept=False)
async def updates(ws: WebSocket):
    await serve_updates(ws.native)
```

baseroute closes the connection when the handler returns, unless the library already closed it or saw the client leave. Tornado and Robyn accept every websocket before the handler runs, so there `accept=False` only changes when your code runs.

## API docs

### How to serve interactive API docs

On FastAPI, Robyn, and Litestar there is nothing to do: `apply` adds the routes to the framework's own document, so they appear next to the app's native routes. FastAPI and Robyn serve it at `/docs` and `/openapi.json`, Litestar at `/schema` (Swagger UI at `/schema/swagger`, the document at `/schema/openapi.json`).

On every other framework, pass an `OpenAPI` to `apply`:

```python
from baseroute import OpenAPI

app = router.apply(Flask(__name__), openapi=OpenAPI(title="Inventory", version="1.2.0"))
```

This serves the document at `/openapi.json`, Swagger UI at `/docs`, and ReDoc at `/redoc`. Pass `docs_url=None` or `redoc_url=None` to leave a page out, or different paths to move them. The pages load their scripts from the jsDelivr CDN.

To write the document to a file instead, for example to generate a client, call `OpenAPI(...).schema(router)` and dump the result as JSON.

### How to describe a route in the API docs

Pass route options to the decorator. A docstring becomes the description:

```python
@router.delete(
    "/items/{item_id:int}",
    summary="Delete an item",
    tags=["items"],
    status=204,
    responses={404: {"description": "No such item"}},
)
def delete_item(item_id: int):
    """Delete the item permanently. This cannot be undone."""
```

Add `deprecated=True` to mark a route as deprecated, `include_in_schema=False` to leave it out, and `operation_id` to fix the name that generated clients use. `name` replaces the function name in the default summary and operation ID.

For anything the options do not cover, pass `openapi_extra`. It is merged into the generated operation, so nested mappings such as `responses` keep their generated keys:

````python
@router.get("/items", openapi_extra={"x-internal": True, "responses": {"200": {"description": "Every item"}}})
def list_items() -> list[Item]: ...
``` In `responses`, a value can also be a model, or a mapping with a `model` key, to document the error body.

To describe a parameter, pass `description`, `examples`, or `deprecated` to its `Query`, `Header`, `Cookie`, `Path`, or `Body` marker.

### How to show authentication in the API docs

`APIKey` and `OAuthBearer` add themselves to the API docs. For your own authentication middleware, override `openapi_security`. Return the security schemes and the requirements that satisfy the middleware:

```python
from baseroute import Middleware, Unauthorized


class KeyAuth(Middleware):
    async def http(self, request, call_next):
        if request.headers.get("x-api-key") != "secret":
            raise Unauthorized()
        return await call_next(request)

    def openapi_security(self):
        return {"apiKey": {"type": "apiKey", "in": "header", "name": "x-api-key"}}, [{"apiKey": []}]
````

Every route behind this middleware is listed with that requirement, and the docs page shows an **Authorize** button. Several requirements in the list are alternatives; when several middleware add requirements, a request must satisfy all of them.

## Frameworks

### How to apply a router to each framework

Call `router.apply(app)` after creating the app. It returns the app, and the framework's own routes and middleware keep working:

| Framework     | Code                                            | Extra to install                       |
| ------------- | ----------------------------------------------- | -------------------------------------- |
| FastAPI       | `app = router.apply(FastAPI())`                 | `baseroute[fastapi]`                   |
| Starlette     | `app = router.apply(Starlette())`               | `baseroute[starlette]`                 |
| Flask         | `app = router.apply(Flask(__name__))`           | `baseroute[flask]` (adds `flask-sock`) |
| Quart         | `app = router.apply(Quart(__name__))`           | `baseroute[quart]`                     |
| Tornado       | `app = router.apply(tornado.web.Application())` | `baseroute[tornado]`                   |
| Robyn         | `app = router.apply(Robyn(__file__))`           | `baseroute[robyn]`                     |
| Falcon (WSGI) | `app = router.apply(falcon.App())`              | `baseroute[falcon]`                    |
| Falcon (ASGI) | `app = router.apply(falcon.asgi.App())`         | `baseroute[falcon]`                    |
| aiohttp       | `app = router.apply(web.Application())`         | `baseroute[aiohttp]`                   |
| Litestar      | `app = router.apply(Litestar())`                | `baseroute[litestar]`                  |

Run the app the way you normally run that framework: uvicorn for FastAPI, Starlette, Falcon ASGI, and Litestar; hypercorn or uvicorn for Quart; any WSGI server for Flask and Falcon WSGI (websockets on Flask need a server supported by `flask-sock`, such as the development server or gunicorn); `app.listen(port)` for Tornado; `app.start()` for Robyn; `web.run_app(app)` or an `AppRunner` for aiohttp. aiohttp freezes the router when the app starts, so apply the router before starting it. `falcon.App` has no websocket support, so applying a router with websocket routes to it raises `ValueError`.

### How to run a router without a framework

`router.asgi()` returns an ASGI app and `router.wsgi()` a WSGI app, each serving only the router's routes. Neither needs a web framework installed:

```python
from baseroute import OpenAPI, Router

router = Router()


@router.get("/items/{id:int}")
def item(id: int):
    return {"id": id}


app = router.asgi(openapi=OpenAPI(title="Items"))
```

Serve `app` with any ASGI server, such as `uvicorn main:app`. For a WSGI server, such as `gunicorn main:app`, use `app = router.wsgi()`. `baseroute.asgi(router)` and `baseroute.wsgi(router)` do the same.

The ASGI app serves websocket routes and mounted ASGI apps too. WSGI has neither, so `router.wsgi()` raises `TypeError` for a router with websocket routes or mounts; serve that router with `router.asgi()`.

To test the routes without starting a server, pass the app to Starlette's `TestClient` or Werkzeug's `Client`:

```python
from starlette.testclient import TestClient

client = TestClient(router.asgi())
assert client.get("/items/3").json() == {"id": 3}
```

### How to let Robyn encode JSON responses

Robyn encodes the dicts and lists its own handlers return with orjson, which is faster than baseroute's encoding. To do the same for baseroute routes, pass `native_json=True` when you apply the router:

```python
from robyn import Robyn

app = router.apply(Robyn(__file__), native_json=True)
```

Use it when your handlers return plain JSON data. Robyn writes NaN and infinity as `null`, and answers 500 for integers beyond 64 bits, dict keys that are not strings, and `float` subclasses. Routes with middleware and results with a custom status or headers still use baseroute's encoding. [Robyn's JSON encoding](reference.md#robyns-json-encoding) lists every difference.

### How to serve the same routes from two apps

Apply one router to each app. Routes, middleware, and included routers are resolved separately for each call, so the apps do not share state through baseroute:

```python
from fastapi import FastAPI
from flask import Flask

public = router.apply(FastAPI())
internal = router.apply(Flask(__name__))
```

### How to mount routes under a prefix

Give the router a prefix, or pass one to `include`:

```python
v1 = Router(prefix="/v1")
v1.get("/status")(lambda: "ok")

api = Router(prefix="/api")
api.include(v1)
api.include(v1, prefix="/latest")
```

This serves `/api/v1/status` and `/api/latest/v1/status`.

To tag every route of a router in the API docs, pass `tags` to `Router` or to `include`. `include` also takes `middleware`, which runs only around the included routes:

```python
api.include(admin, prefix="/admin", tags=["admin"], middleware=[APIKey({"admin-k3y": "admin"})])
```

A route with the path `/` is served at the prefix itself: `/api/v1`. To serve it at `/api/v1/` instead, as FastAPI does, create the router that holds the route with `trailing_slash=True`:

```python
last = Router(trailing_slash=True)
last.get("/")(lambda: ["a", "b"])

api = Router(prefix="/api/v1")
api.include(last, prefix="/last")
```

This serves `/api/v1/last/`. A request for `/api/v1/last` gets a redirect on FastAPI, Starlette, Flask, and Quart, the same route on Robyn and Litestar, and 404 elsewhere; the [reference](reference.md#path-templates) lists each case.

### How to run behind a proxy that serves the app under a path

When a proxy serves the app at `https://example.com/inventory/`, keep the routes as they are and tell the server about the prefix in the form it expects:

- uvicorn (FastAPI, Starlette, Quart, Litestar): have the proxy strip `/inventory` from the path and run `uvicorn app:app --root-path /inventory`.
- gunicorn (Flask, Falcon): have the proxy pass the full path and run `SCRIPT_NAME=/inventory gunicorn app:app`. gunicorn moves the prefix from the path to `SCRIPT_NAME`.
- Any WSGI server: have the proxy strip the prefix and send `X-Forwarded-Prefix: /inventory`, and wrap the WSGI app in werkzeug's `ProxyFix` with `x_prefix=1`, for example `app.wsgi_app = ProxyFix(app.wsgi_app, x_prefix=1)` on Flask.

`request.root_path` is then `/inventory`, and `request.url` and `request.path` include it. Use it for links and redirects you build yourself:

```python
from baseroute import RedirectResponse, Request


@router.get("/old")
def old(request: Request):
    return RedirectResponse(f"{request.root_path}/items")
```

baseroute adds the prefix itself to the `OAuthLogin` redirects and callback URL, to the redirect from `login.required()`, and to the Swagger UI and ReDoc pages served for `OpenAPI`, whose document then lists `/inventory` under `servers`. FastAPI's own docs pages do the same.

Tornado, aiohttp, and Robyn have no root path setting. For those, have the proxy pass the full path and give the router the prefix, `Router(prefix="/inventory")`. Falcon's ASGI app does not remove the root path before matching routes; see [Framework support](reference.md#framework-support).

### How to serve another ASGI app behind your middleware

Mount the app on a router. The router's middleware, such as authentication, runs for every request and websocket under the mount path before the app sees it:

```python
from fastapi import FastAPI
from starlette.staticfiles import StaticFiles

from baseroute import APIKey, Router

private = Router(prefix="/private", middleware=[APIKey({"key-1": "service"})])
private.mount("/files", StaticFiles(directory="files"))

app = private.apply(FastAPI())
```

A request for `/private/files/report.pdf` without a valid key gets 401; with one, `StaticFiles` serves `report.pdf`. Pass `middleware=[...]` to `mount` to add middleware for that app only.

Middleware can change the status and headers of the app's response, so `CORS` and `Sessions` work as they do for routes, but it cannot read or rewrite the body, which goes to the client as the app sends it. Mounts work on FastAPI, Starlette, Quart, Litestar, `falcon.asgi.App`, and the app from `router.asgi()`; applying a router with mounts to another framework raises `TypeError`.

## Benchmarks

### How to run the benchmarks

The benchmarks live in `benchmarks/`, outside the test suite, and run from the repository root after installing the development extras (`make develop`).

To time the work baseroute does for each request inside one process, with no server or network:

```bash
make benchmark
```

This runs `benchmarks/test_hot_paths.py` with pytest-benchmark in a few seconds. Pass pytest-benchmark options to compare runs, for example `python -m pytest benchmarks/test_hot_paths.py --benchmark-autosave` on one branch and `python -m pytest benchmarks/test_hot_paths.py --benchmark-compare` on another.

To compare handlers written natively with the same handlers written with baseroute, over HTTP, on every framework:

```bash
make benchmark-http
```

Install [oha](https://github.com/hatoo/oha) first (`cargo install oha`, or your package manager) and make sure it is on `PATH`. Without it, the script falls back to an httpx2 client running in the same Python process, which is slower than most of the servers and hides most of the difference; the output says which load generator was used. A full run takes about seven minutes.

To limit the run or change the load, call the script directly:

```bash
python -m benchmarks.http --frameworks fastapi flask --duration 10 --concurrency 32
```

`--frameworks` takes any of `fastapi`, `starlette`, `flask`, `quart`, `tornado`, `robyn`, `falcon`, `falcon-asgi`, `aiohttp`, and `litestar` (default: all). `--duration` is seconds of load per endpoint (default 5), after a one-second warm-up, and `--concurrency` is the number of open connections (default 64). The script prints a Markdown table of requests per second and p50 and p99 latency for each endpoint. Before measuring, it checks that the native and baseroute apps return the same status and body for every endpoint, and it stops if any request under load gets an error or a status other than 200.

To check that baseroute stays within 10% of native on every framework, as CI does on each pull request:

```bash
make benchmark-check
```

This needs oha on `PATH` and skips every framework without it. For each framework it starts the native and baseroute servers side by side, alternates half-second loads between them for seven rounds per endpoint, and fails if the median overhead of any endpoint is over its limit. When an endpoint is over, the framework is measured again with new server processes and three times as many rounds, and it fails only if that endpoint's median over the rounds of both measurements is over its limit. Single rounds swing by 10 to 15% either way, so a median of a few rounds can land several points from the true overhead. On Linux, both servers run on the first CPU and oha on the others, so the servers do not compete with oha and both get the same CPU. Only one server is under load at a time. A limit other than 10% for an endpoint would be listed with its reason in `KNOWN` in `benchmarks/test_http_overhead.py`; there are none. A full run takes about six minutes. CI runs the check on Python 3.12; see [the WSGI cost on Python 3.11](explanation.md#performance) for why. To change the 10% limit or the length of the run, set `BASEROUTE_OVERHEAD_LIMIT` (default 0.10), `BASEROUTE_OVERHEAD_ROUNDS` (default 7), or `BASEROUTE_OVERHEAD_DURATION` (seconds per load, default 0.5). To check some frameworks only, select them with `-k`:

```bash
python -m pytest -s benchmarks/test_http_overhead.py -k "fastapi or flask"
```

To add a framework, write a function in `benchmarks/http.py` that returns the native app when called with `native=True` and the framework's empty app with the baseroute router applied otherwise, then add a line for it to `FRAMEWORKS` with the function that serves it.
