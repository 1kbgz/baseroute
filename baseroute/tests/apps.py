"""One router, served by every supported backend. Run as `python apps.py <backend> <port>`."""

import asyncio
import base64
import contextlib
import functools
import gc
import hashlib
import importlib.util
import io
import json
import sys
import tempfile
import threading
import time
from contextvars import ContextVar
from pathlib import Path
from typing import Annotated
from urllib.parse import urlencode

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm
from pydantic import BaseModel, Field

from baseroute import (
    CORS,
    APIKey,
    BackgroundTasks,
    BasicAuth,
    EventSourceResponse,
    FileResponse,
    Form,
    FormData,
    Header,
    HTMLResponse,
    HTTPException,
    Identity,
    MaxBodySize,
    MemorySessionStore,
    Middleware,
    NotFound,
    OAuthBearer,
    OAuthLogin,
    OpenAPI,
    PlainTextResponse,
    Query,
    RedirectResponse,
    Request,
    Response,
    Router,
    ServerSentEvent,
    Sessions,
    StreamingResponse,
    Unauthorized,
    UploadFile,
    WebSocket,
    WebSocketClose,
    WebSocketException,
    current_request,
)
from baseroute.router import _Include, _Mount, _WebSocketRoute

BACKENDS = (
    "fastapi",
    "starlette",
    "flask",
    "quart",
    "tornado",
    "robyn",
    "robyn-native-json",
    "falcon",
    "falcon-asgi",
    "aiohttp",
    "litestar",
    "asgi",
    "wsgi",
)
HERE = Path(__file__)


class NewWidget(BaseModel):
    name: str
    size: int = Field(gt=0)


class Widget(NewWidget):
    id: int


AUDIENCE = "baseroute-tests"


def waiting_pair():
    """Two sync functions that each wait for the other, so both return True only if they run at the same time."""
    started, released = threading.Event(), threading.Event()

    def first():
        started.set()
        return released.wait(5)

    def second():
        ok = started.wait(5)
        released.set()
        return ok

    return first, second


def whoami(identity: Identity):
    return {"subject": identity.subject, "scopes": sorted(identity.scopes), "scheme": identity.scheme}


def idp_router(issuer: str) -> Router:
    """A minimal OpenID provider: discovery, a key set, a token minting endpoint, and introspection."""
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_jwk = {**RSAAlgorithm.to_jwk(private_key.public_key(), as_dict=True), "kid": "test", "alg": "RS256", "use": "sig"}
    idp = Router(prefix="/idp")

    @idp.get("/.well-known/openid-configuration")
    def discovery():
        return {
            "issuer": issuer,
            "jwks_uri": f"{issuer}/jwks",
            "introspection_endpoint": f"{issuer}/introspect",
            "authorization_endpoint": f"{issuer}/authorize",
            "token_endpoint": f"{issuer}/oauth/token",
        }

    def sign(claims: dict, expires_in: int = 300) -> str:
        return jwt.encode({"iss": issuer, "exp": int(time.time()) + expires_in, **claims}, private_key, "RS256", headers={"kid": "test"})

    def unsign(token: str, audience: str) -> dict:
        return jwt.decode(token, private_key.public_key(), ["RS256"], audience=audience, issuer=issuer)

    @idp.get("/authorize")
    def authorize(client_id: str, redirect_uri: str, state: str, nonce: str, code_challenge: str, scope: str = ""):
        # signs everything the token endpoint will check into the code, and logs in as alice without asking
        code = sign(
            {
                "aud": "code",
                "sub": "alice",
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "nonce": nonce,
                "challenge": code_challenge,
                "scope": scope,
            },
            60,
        )
        return RedirectResponse(f"{redirect_uri}?{urlencode({'code': code, 'state': state})}", 302)

    @idp.post("/oauth/token")
    def oauth_token(form: FormData, request: Request):
        if request.headers.get("authorization") != "Basic " + base64.b64encode(b"tests:secret").decode():
            return {"error": "invalid_client"}, 401
        try:
            if form["grant_type"] == "refresh_token":
                grant = unsign(str(form["refresh_token"]), "refresh")
            else:
                grant = unsign(str(form["code"]), "code")
                verifier = str(form["code_verifier"]).encode()
                challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier).digest()).rstrip(b"=").decode()
                if form["redirect_uri"] != grant["redirect_uri"] or challenge != grant["challenge"]:
                    return {"error": "invalid_grant"}, 400
        except jwt.PyJWTError:
            return {"error": "invalid_grant"}, 400
        user = {"sub": grant["sub"], "scope": grant["scope"]}
        tokens = {
            "access_token": sign({"aud": AUDIENCE, **user}),
            "refresh_token": sign({"aud": "refresh", **user}, 3600),
            "token_type": "Bearer",
            "expires_in": int(request.query.get("expires_in", "300")),
            "scope": grant["scope"],
        }
        if "nonce" in grant:
            tokens["id_token"] = sign({"aud": "tests", "sub": grant["sub"], "nonce": grant["nonce"], "name": "Alice"})
        return tokens

    @idp.get("/jwks")
    def jwks():
        return {"keys": [public_jwk]}

    @idp.get("/token")
    def token(sub: str, scope: str = "", expires_in: int = 300):
        claims = {"iss": issuer, "aud": AUDIENCE, "sub": sub, "scope": scope, "exp": int(time.time()) + expires_in}
        return {"access_token": jwt.encode(claims, private_key, "RS256", headers={"kid": "test"})}

    @idp.post("/introspect")
    def introspect(form: FormData, request: Request):
        if request.headers.get("authorization") != "Basic " + base64.b64encode(b"tests:secret").decode():
            raise Unauthorized()
        token = form.get("token", "")
        if not isinstance(token, str) or not token.startswith("opaque-"):
            return {"active": False}
        return {"active": True, "sub": token.removeprefix("opaque-"), "scope": "read", "aud": AUDIENCE, "iss": issuer}

    return idp


def auth_router(issuer: str) -> Router:
    oauth = OAuthBearer(issuer=issuer, audience=AUDIENCE)
    bearer = Router(prefix="/oauth", middleware=[oauth])
    bearer.get("/me")(whoami)
    bearer.get("/admin", middleware=[oauth.requires("admin")])(whoami)

    @bearer.websocket("/ws")
    async def bearer_ws(ws: WebSocket, identity: Identity):
        await ws.send_text(f"hello {identity.subject}")

    opaque = Router(prefix="/opaque", middleware=[OAuthBearer(introspection_url=f"{issuer}/introspect", client_id="tests", client_secret="secret")])
    opaque.get("/me")(whoami)

    keys = Router(prefix="/keys", middleware=[APIKey({"key-1": "service"}, cookie="api_key")])
    keys.get("/me")(whoami)

    @keys.websocket("/ws")
    async def keys_ws(ws: WebSocket, identity: Identity):
        await ws.send_text(f"hello {identity.subject}")

    basic = Router(prefix="/basic", middleware=[BasicAuth({"alice": "pässword"})])
    basic.get("/me")(whoami)

    login = OAuthLogin(issuer=issuer, client_id="tests", client_secret="secret")
    web = Router(middleware=[Sessions("session-secret-for-tests")])
    web.include(login.router)
    members = Router(prefix="/members", middleware=[login.required()])
    members.get("/me")(whoami)

    @members.get("/token")
    async def member_token(request: Request):
        return {"token": await login.access_token(request)}

    web.include(members)

    router = Router()
    router.include(idp_router(issuer))
    router.include(web)
    router.include(bearer)
    router.include(opaque)
    router.include(keys)
    router.include(basic)
    return router


class TokenAuth(Middleware):
    """Accepts `authorization: secret`, or `?token=secret` on websockets."""

    async def http(self, request, call_next):
        self.check(request, request.headers.get("authorization"))
        return await call_next(request)

    async def websocket(self, ws, call_next):
        self.check(ws, ws.query.get("token"))
        await call_next(ws)

    def check(self, conn, token):
        if token != "secret":
            raise Unauthorized()
        conn.identity = Identity("alice", frozenset({"read"}), scheme="token")


def foreign_app():
    """A plain ASGI app, mounted as a framework's app would be. It reports the scope it got, and `/stream` waits for `/release`."""
    release = asyncio.Event()

    async def app(scope, receive, send):
        where = {"root_path": scope["root_path"], "path": scope["path"]}
        if scope["type"] == "websocket":
            await receive()
            await send({"type": "websocket.accept"})
            await send({"type": "websocket.send", "text": json.dumps(where)})
            await send({"type": "websocket.close", "code": 1000})
            return
        body, more = b"", True
        while more:
            message = await receive()
            body, more = body + message.get("body", b""), message.get("more_body", False)
        if scope["path"].endswith("/stream"):
            release.clear()
            await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"text/plain")]})
            await send({"type": "http.response.body", "body": b"first;", "more_body": True})
            try:
                async with asyncio.timeout(5):
                    await release.wait()
                last = b"second"
            except TimeoutError:
                last = b"timeout"
            await send({"type": "http.response.body", "body": last})
            return
        if scope["path"].endswith("/release"):
            release.set()
        await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"application/json"), (b"x-app", b"foreign")]})
        await send({"type": "http.response.body", "body": json.dumps({**where, "method": scope["method"], "body": body.decode()}).encode()})

    return app


def build_router() -> Router:
    api = Router(prefix="/api")

    @api.middleware
    async def tag(request, call_next):
        response = await call_next(request)
        response.headers["x-baseroute"] = request.method
        return response

    @api.get("/items/{item_id:int}")
    async def get_item(item_id: int, q: str | None = None, limit: int = 10):
        return {"id": item_id, "q": q, "limit": limit}

    @api.delete("/items/{item_id:int}")
    def delete_item(item_id: int):
        if item_id == 0:
            raise NotFound()

    @api.post("/items")
    def create_item(item: dict):
        return item, 201, {"location": "/api/items/1"}

    @api.get("/files/{rest:path}")
    def files(rest: str):
        return rest

    @api.get("/words/{word}")
    def word(word: str):
        return word

    @api.route("/echo", methods=["PUT", "PATCH"])
    async def echo(request: Request):
        return {"method": request.method, "body": await request.text(), "header": request.headers.get("X-Test")}

    @api.get("/teapot")
    async def teapot():
        raise HTTPException(418, {"error": "teapot"})

    @api.get("/whoami")
    def whoami(request: Request):
        url = request.url
        return {
            "path": request.path,
            "root_path": request.root_path,
            "query": url.query,
            "host": url.hostname,
            "client": request.client.host if request.client else None,
        }

    @api.route("/inspect", methods=["GET", "POST"])
    async def inspect_request(request: Request):
        body = await request.body()
        # once read, the body can be read and streamed again
        again = [chunk async for chunk in request.stream()] + [await request.body()]
        return {
            "body": [body.decode()] + [b.decode() for b in again],
            "url": request.url,
            "query": request.query.multi_items(),
            "lookup": [request.query.get(name) for name in ("a", "b", "c", "é", "missing")],
            "headers": request.headers.multi_items(),
            "cookies": request.cookies,
            "client": request.client and request.client.host,
        }

    @api.get("/cookies")
    def cookies(request: Request):
        response = Response(request.cookies.get("session", "none"))
        response.set_cookie("session", "abc", httponly=True)
        response.set_cookie("theme", "dark")
        return response

    @api.get("/old")
    def old():
        return RedirectResponse("/api/items/1")

    @api.get("/stream")
    def stream():
        async def chunks():
            for i in range(3):
                await asyncio.sleep(0)
                yield f"chunk{i};"

        return StreamingResponse(chunks(), media_type="text/plain")

    streaming = {"open": 0, "stop": False}

    @api.get("/endless-async")
    def endless_async():
        async def chunks():
            streaming.update(open=streaming["open"] + 1, stop=False)
            try:
                for i in range(1000):
                    if streaming["stop"]:
                        return
                    await asyncio.sleep(0.01)
                    yield f"chunk{i};"
            finally:
                streaming["open"] -= 1

        return StreamingResponse(chunks(), media_type="text/plain")

    @api.get("/endless-async/open")
    def endless_async_open():
        return streaming

    @api.post("/endless-async/stop")
    def endless_async_stop():
        streaming["stop"] = True

    request_tag: ContextVar[str | None] = ContextVar("request_tag", default=None)

    @api.get("/context")
    def context():
        previous = request_tag.get()
        request_tag.set("set")
        return {"previous": previous}

    @api.get("/asyncio")
    async def asyncio_features(wait: bool = False):
        # what a handler can rely on, whether it waits or not: a running loop, a current task, timeouts and task groups
        timed_out = False
        async with asyncio.TaskGroup() as group:
            if wait:
                group.create_task(asyncio.sleep(0.01))
                try:
                    async with asyncio.timeout(0.01):
                        await asyncio.Event().wait()
                except TimeoutError:
                    timed_out = True
        return {"task": asyncio.current_task() is not None, "running": asyncio.get_running_loop().is_running(), "timed_out": timed_out}

    background: dict[str, object] = {"ran": False}

    async def mark_background():
        background["ran"] = True

    @api.get("/background")
    async def start_background():
        background["ran"] = False
        # held so the task is not collected before it runs
        background["task"] = asyncio.create_task(mark_background())

    @api.get("/background/ran")
    def background_ran():
        return {"ran": background["ran"]}

    @api.get("/events")
    def events():
        return EventSourceResponse([ServerSentEvent("hello", event="greeting", id="1"), {"n": 2}])

    @api.get("/download")
    def download():
        return FileResponse(HERE, filename="apps.py")

    @api.get("/file")
    def file():
        response = FileResponse(HERE, headers={"x-file": "yes"})
        response.set_cookie("seen", "1")
        return response

    async def rewrap(request, call_next):
        response = await call_next(request)
        return StreamingResponse(response.body_iterator(), response.status, response.headers.multi_items())

    api.get("/file-rewrapped", middleware=[rewrap])(file)

    class SmallChunks(FileResponse):
        chunk_size = 4096

    @api.get("/file-chunked")
    def file_chunked():
        response = SmallChunks(HERE, headers={"x-file": "yes"})
        response.set_cookie("seen", "1")
        return response

    # sparse where the file system allows, and larger than the socket buffers, so a client that stops reading stops the send;
    # shared by every server and never deleted, because servers stopped with SIGTERM skip atexit
    big = Path(tempfile.gettempdir()) / "baseroute-tests-big.bin"
    with open(big, "ab") as f:
        f.truncate(64 * 1024 * 1024)

    @api.get("/big")
    def big_file():
        return FileResponse(big)

    @api.get("/big/open")
    def big_open():
        return {"open": any(isinstance(o, io.BufferedReader) and o.name == str(big) and not o.closed for o in gc.get_objects())}

    @api.post("/upload")
    async def upload(form: FormData):
        out = {}
        for key, value in form.multi_items():
            out[key] = [value.filename, value.content_type, len(await value.read())] if isinstance(value, UploadFile) else value
        return out

    @api.post("/upload/limited")
    async def upload_limited(form: Annotated[FormData, Form(max_files=1, max_fields=2, max_part_size=1024)]):
        return {"items": len(form.multi_items())}

    @api.post("/count")
    async def count(request: Request):
        return {"bytes": sum([len(chunk) async for chunk in request.stream()])}

    # each waits for the other, so both succeed only if two sync handlers can run at once
    started, released = threading.Event(), threading.Event()

    @api.get("/blocking")
    def blocking():
        started.set()
        return {"released": released.wait(5)}

    @api.get("/unblock")
    def unblock():
        ok = started.wait(5)
        released.set()
        return {"started": ok}

    # the same pairing for sync stream iterators and a sync APIKey verify, with async handlers
    stream_first, stream_second = waiting_pair()

    def wait_chunks(wait):
        yield str(wait())

    @api.get("/stream-blocking")
    async def stream_blocking():
        return StreamingResponse(wait_chunks(stream_first))

    @api.get("/stream-unblock")
    async def stream_unblock():
        return EventSourceResponse(wait_chunks(stream_second))

    endless_state = {"closed": False}

    @api.get("/endless")
    async def endless():
        def chunks():
            endless_state["closed"] = False
            try:
                while True:
                    time.sleep(0.01)
                    yield b"x" * 1024
            finally:
                endless_state["closed"] = True

        return StreamingResponse(chunks())

    @api.get("/endless-closed")
    async def endless_closed():
        return endless_state

    verify_first, verify_second = waiting_pair()

    @api.get("/verify", middleware=[APIKey(verify=lambda key: verify_first() if key == "first" else verify_second())])
    async def verified(identity: Identity):
        return {"scheme": identity.scheme}

    uploading = {"chunks": 0, "active": False}

    @api.post("/progress")
    async def upload_progress(request: Request):
        uploading.update(chunks=0, active=True)
        try:
            async for _ in request.stream():
                uploading["chunks"] += 1
        finally:
            uploading["active"] = False
        return uploading

    @api.get("/progress")
    def progress():
        return uploading

    admin = Router()

    @admin.middleware
    async def auth(request, call_next):
        if request.headers.get("authorization") != "secret":
            raise Unauthorized()
        return await call_next(request)

    @admin.get("/")
    def admin_index():
        return "admin"

    api.include(admin, prefix="/admin")

    slashed = Router(trailing_slash=True)

    @slashed.get("/")
    def slashed_index():
        return "slashed"

    api.include(slashed, prefix="/slashed")

    cors = Router(prefix="/cors", middleware=[CORS(["https://app.example"], allow_methods=["GET", "PUT"], allow_headers=["x-token"])])

    @cors.get("/data")
    def cors_data():
        return {"ok": True}

    @cors.put("/data")
    def cors_put():
        return {"put": True}

    secure = Router(prefix="/secure", middleware=[TokenAuth()])

    @secure.get("/me")
    def me(identity: Identity):
        return {"subject": identity.subject, "scopes": sorted(identity.scopes)}

    @secure.websocket("/ws")
    async def secure_ws(ws: WebSocket, identity: Identity):
        await ws.send_text(f"hello {identity.subject}")

    @secure.websocket("/deferred", accept=False)
    async def secure_deferred(ws: WebSocket, identity: Identity):
        await ws.accept()
        await ws.send_text(f"hello {identity.subject}")

    mounted = Router(prefix="/mounted", middleware=[TokenAuth()])

    @mounted.middleware
    async def mark(request, call_next):
        response = await call_next(request)
        response.headers["x-mounted"] = response.headers.get("x-app", "baseroute")
        return response

    async def replace(request, call_next):
        await call_next(request)
        return {"replaced": True}

    async def read_body(request, call_next):
        request.state["body"] = await request.body()
        return await call_next(request)

    mounted.mount("/app", foreign_app())
    mounted.mount("/replaced", foreign_app(), middleware=[replace])
    mounted.mount("/read", foreign_app(), middleware=[read_body])

    typed = Router(prefix="/typed")

    @typed.post("/widgets", status=201, tags=["widgets"])
    def create_widget(widget: NewWidget, x_request_id: Annotated[str, Header()] = "") -> Widget:
        return Widget(id=1, **widget.model_dump())

    @typed.get("/widgets/{widget_id:int}", response_model=Widget, tags=["widgets"])
    def get_widget(widget_id: int, size: Annotated[int, Query(description="widget size")] = 3):
        return {"id": widget_id, "name": "w", "size": size, "internal": "hidden"}

    @typed.delete("/widgets/{widget_id:int}", tags=["widgets"])
    async def delete_widget(widget_id: int):
        if widget_id == 0:
            raise HTTPException(404, "no such widget")
        return {"deleted": widget_id}

    router = Router()
    router.include(api)
    router.include(cors)
    router.include(secure)
    router.include(mounted)
    router.include(typed)

    @router.get("/")
    def index():
        return HTMLResponse("<h1>baseroute</h1>")

    @router.get("/big-integer")
    def big_integer():
        return {"value": 2**64}

    @router.websocket("/ws/echo")
    async def ws_echo(ws: WebSocket):
        async for message in ws:
            await ws.send(message)

    @router.websocket("/ws/json")
    async def ws_json(ws: WebSocket, name: str = "anon"):
        data = await ws.receive_json()
        await ws.send_json({"name": name, "data": data})

    @router.websocket("/ws/context")
    async def ws_context(ws: WebSocket):
        await ws.send_text(str(request_tag.get()))
        request_tag.set("set")

    @router.websocket("/ws/where")
    async def ws_where(ws: WebSocket):
        await ws.send_json({"path": ws.path, "root_path": ws.root_path})

    @router.websocket("/ws/reject")
    async def ws_reject(ws: WebSocket):
        raise WebSocketException(4001, "go away")

    @router.websocket("/ws/deferred", accept=False)
    async def ws_deferred(ws: WebSocket, refuse: bool = False):
        if refuse:
            raise WebSocketException(WebSocketClose.TRY_AGAIN_LATER, "busy")
        await ws.accept()
        await ws.send_text("accepted")

    @router.websocket("/ws/native", accept=False)
    async def ws_native(ws: WebSocket):
        # on the ASGI frameworks, as a framework's own websocket handler would be given the connection
        native = ws.native
        await native.accept()
        await (native.send_text if hasattr(native, "send_text") else native.send)("native")
        await native.close(1000)

    @router.websocket("/ws/native-receive", accept=False)
    async def ws_native_receive(ws: WebSocket):
        # likewise, until the client leaves
        native = ws.native
        await native.accept()
        with contextlib.suppress(Exception):
            await (native.receive if hasattr(native, "receive") else native.receive_data)()

    send_error = {"error": None}

    @router.websocket("/ws/send-until-closed")
    async def ws_send_until_closed(ws: WebSocket):
        await ws.send_text("ready")
        try:
            while True:
                await asyncio.sleep(0.01)
                await ws.send_text("tick")
        except BaseException as e:
            send_error["error"] = f"{type(e).__module__}.{type(e).__qualname__}"
            raise

    @router.get("/ws/send-until-closed/error")
    def ws_send_error():
        return send_error

    done: dict[str, list[str]] = {}

    def record(key: str, what: str) -> None:
        done.setdefault(key, []).append(what)

    async def record_async(key: str, what: str) -> None:
        await asyncio.sleep(0)
        record(key, what)

    def fail() -> None:
        raise RuntimeError("background task failed")

    @router.post("/background/{key}")
    def background_tasks(key: str, tasks: BackgroundTasks):
        tasks.add_task(record, key, "sync")
        tasks.add_task(fail)
        tasks.add_task(record_async, key, "async")
        return {"queued": key}

    @router.delete("/background/{key}")
    async def background_no_content(key: str, tasks: BackgroundTasks):
        tasks.add_task(record, key, "deleted")

    @router.put("/background/{key}")
    def background_response(key: str):
        response = PlainTextResponse("put")
        response.background = functools.partial(record_async, key, "response")
        return response

    @router.get("/background/{key}")
    def background_done(key: str):
        return done.get(key, [])

    stored = Router(prefix="/stored-session", middleware=[Sessions("store-secret", cookie="sid", store=MemorySessionStore())])

    @stored.post("/visit")
    async def stored_visit(request: Request):
        request.session["visits"] = request.session.get("visits", 0) + 1
        return request.session

    @stored.delete("/visit")
    def stored_forget(request: Request):
        request.session.clear()

    router.include(stored)

    limited = Router(prefix="/limited", middleware=[MaxBodySize(1000)])

    @limited.post("/body")
    async def limited_body(request: Request):
        return {"size": len(await request.body())}

    @limited.post("/form")
    async def limited_form(request: Request):
        return sorted((await request.form()).keys())

    router.include(limited)

    class Teapot(Exception):
        pass

    errors = Router(prefix="/handled", middleware=[APIKey({"key-1": "service"}, required=False)])

    @errors.exception_handler(Teapot)
    async def handle_teapot(request: Request, exc: Teapot):
        return {"teapot": request.url.path}, 418

    @errors.exception_handler(401)
    def to_login(request: Request, exc: HTTPException):
        return RedirectResponse(f"/login?next={request.url.path}", status=303)

    @errors.get("/teapot")
    def raises_teapot():
        raise Teapot()

    @errors.get("/login-required")
    def login_required(identity: Identity):
        return {"subject": identity.subject}

    bare = Router(prefix="/handled-direct")
    bare.add_exception_handler(Teapot, lambda request, exc: ("short and stout", 418))
    bare.get("/teapot")(raises_teapot)
    router.include(errors)
    router.include(bare)

    @router.get("/links/{slug}/{rest:path}", name="link")
    def link(request: Request, slug: str, rest: str):
        return {"path": router.url_path_for("link", slug=slug, rest=rest), "url": router.url_for(request, "link", slug=slug, rest=rest)}

    return router


def mcp_router() -> Router:
    from fastmcp import Context

    router = Router(prefix="/tools", middleware=[APIKey({"key-1": "service"})])
    mcp = router.mcp()

    @mcp.tool
    def add(a: int, b: int) -> int:
        return a + b

    @mcp.tool
    def whoami() -> str | None:
        identity = current_request().identity
        return identity.subject if identity else None

    @mcp.tool
    async def count(ctx: Context, to: int) -> int:
        for i in range(to):
            await ctx.report_progress(i + 1, to)
            await asyncio.sleep(0.01)
        return to

    late = {"started": 0, "running": 0}

    @mcp.tool
    async def late_progress(ctx: Context) -> str:
        late["started"] += 1
        late["running"] += 1
        try:
            await asyncio.sleep(0.5)
            for i in range(400):
                await ctx.report_progress(i, 400)
                await asyncio.sleep(0.02)
            return "done"
        finally:
            late["running"] -= 1

    @router.get("/late")
    def late_state():
        return late

    return router


def make_app(backend: str, port: int = 0):
    router = build_router()
    router.include(auth_router(f"http://127.0.0.1:{port}/idp"))
    if importlib.util.find_spec("fastmcp") is not None:
        router.include(mcp_router())
    if backend == "fastapi":
        from fastapi import FastAPI

        app = FastAPI()
    elif backend == "starlette":
        from starlette.applications import Starlette

        app = Starlette()
    elif backend == "flask":
        from flask import Flask

        app = Flask(__name__)
    elif backend == "quart":
        from quart import Quart

        app = Quart(__name__)
    elif backend == "tornado":
        from tornado.web import Application

        app = Application()
    elif backend in ("robyn", "robyn-native-json"):
        from robyn import Robyn

        app = Robyn(__file__)
    elif backend == "falcon":
        import falcon

        app = falcon.App()
        router = _without(router, (_WebSocketRoute, _Mount))
    elif backend == "falcon-asgi":
        import falcon.asgi

        app = falcon.asgi.App()
    elif backend == "aiohttp":
        from aiohttp import web

        app = web.Application()
    elif backend == "litestar":
        from litestar import Litestar

        app = Litestar()
    elif backend == "asgi":
        return router.asgi(openapi=OpenAPI(title="baseroute tests"))
    elif backend == "wsgi":
        return _without(router, (_WebSocketRoute, _Mount)).wsgi(openapi=OpenAPI(title="baseroute tests"))
    else:
        raise ValueError(backend)
    if backend in ("flask", "tornado", "robyn", "robyn-native-json", "aiohttp"):
        router = _without(router, (_Mount,))
    return router.apply(app, openapi=OpenAPI(title="baseroute tests"), native_json=backend == "robyn-native-json")


def _without(router: Router, kinds: tuple[type, ...]) -> Router:
    router._entries = [e for e in router._entries if not isinstance(e, kinds)]
    for entry in router._entries:
        if isinstance(entry, _Include):
            _without(entry.router, kinds)
    return router


def _strip_root_path(app):
    """Remove the root path from the ASGI `path`, which uvicorn includes and falcon.asgi.App does not expect."""

    async def stripped(scope, receive, send):
        if scope["type"] != "lifespan":
            scope = {**scope, "path": scope["path"].removeprefix(scope["root_path"]) or "/"}
        await app(scope, receive, send)

    return stripped


def _script_name(app, root_path: str):
    def with_script_name(environ, start_response):
        environ["SCRIPT_NAME"] = root_path
        return app(environ, start_response)

    return with_script_name


def serve(backend: str, port: int, root_path: str = "") -> None:
    """Serve on `port`. With `root_path`, serve as if behind a proxy that strips that prefix, on backends that have one."""
    app = make_app(backend, port)
    if backend in ("fastapi", "starlette", "quart", "falcon-asgi", "litestar", "asgi"):
        import uvicorn

        if root_path and backend == "falcon-asgi":
            app = _strip_root_path(app)
        uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning", root_path=root_path)
    elif backend in ("flask", "falcon", "wsgi"):
        import socket

        from werkzeug.serving import run_simple

        # http.server looks up the fully qualified host name on bind, which can hang for a long time on macOS runners
        def getfqdn(name: str = "") -> str:
            return name or "localhost"

        setattr(socket, "getfqdn", getfqdn)  # noqa: B010
        run_simple("127.0.0.1", port, _script_name(app, root_path) if root_path else app, threaded=True)
    elif backend == "tornado":

        async def main():
            app.listen(port, "127.0.0.1")
            await asyncio.Event().wait()

        asyncio.run(main())
    elif backend in ("robyn", "robyn-native-json"):
        app.start(host="127.0.0.1", port=port)
    elif backend == "aiohttp":
        from aiohttp import web

        web.run_app(app, host="127.0.0.1", port=port, print=None)


if __name__ == "__main__":
    serve(sys.argv[1], int(sys.argv[2]), *sys.argv[3:])
