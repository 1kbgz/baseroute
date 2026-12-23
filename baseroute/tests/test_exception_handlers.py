import asyncio

import pytest

from baseroute import APIKey, HTTPException, JSONResponse, NotFound, RedirectResponse, Request, Router, Unauthorized


class Conflict(Exception):
    pass


class Locked(Conflict):
    pass


def call(router: Router, path: str, method: str = "GET", headers=None, template=None, path_params=None):
    routes, _ = router.compile()
    (route,) = [r for r in routes if r.pattern.template == (template or path)]
    return asyncio.run(route.dispatch(Request(method, path, headers=headers or {}, path_params=path_params or {})))


def build(*, middleware=()):
    router = Router(middleware=middleware)

    @router.exception_handler(Conflict)
    async def conflict(request: Request, exc: Conflict):
        return JSONResponse({"conflict": type(exc).__name__, "path": request.url.path}, status=409)

    @router.exception_handler(401)
    def to_login(request, exc):
        return RedirectResponse(f"/login?next={request.url.path}", status=303)

    # async, because on Python 3.11 coverage stops recording the caller's lines after a sync handler raises in its thread
    @router.get("/conflict")
    async def raises_conflict():
        raise Conflict()

    @router.get("/locked")
    async def raises_locked():
        raise Locked()

    @router.get("/unauthorized")
    def raises_unauthorized():
        raise Unauthorized()

    @router.get("/forbidden")
    async def raises_forbidden():
        raise HTTPException(403, "no")

    @router.get("/other")
    def raises_other():
        raise ValueError("unhandled")

    return router


@pytest.mark.parametrize("with_middleware", [False, True])
def test_handlers_by_class_and_status(with_middleware):
    async def passthrough(request, call_next):
        return await call_next(request)

    router = build(middleware=[passthrough] if with_middleware else [])
    response = call(router, "/conflict")
    assert (response.status, response.body) == (409, b'{"conflict":"Conflict","path":"/conflict"}')
    # a subclass uses its base class's handler
    assert call(router, "/locked").body == b'{"conflict":"Locked","path":"/locked"}'
    redirect = call(router, "/unauthorized")
    assert (redirect.status, redirect.headers["location"]) == (303, "/login?next=/unauthorized")
    # an HTTPException without a handler for its status or class is the usual response
    assert (call(router, "/forbidden").status, call(router, "/forbidden").body) == (403, b"no")
    with pytest.raises(ValueError, match="unhandled"):
        call(router, "/other")


def test_middleware_errors_use_the_handlers():
    router = build(middleware=[APIKey(["k"])])
    redirect = call(router, "/forbidden")
    assert (redirect.status, redirect.headers["location"]) == (303, "/login?next=/forbidden")
    assert call(router, "/forbidden", headers={"x-api-key": "k"}).status == 403


def test_path_conversion_failure_uses_a_404_handler():
    router = Router()
    router.add_exception_handler(404, lambda request, exc: ({"missing": request.url.path}, 404))
    router.get("/items/{id:int}")(lambda id: {"id": id})
    assert call(router, "/items/x", template="/items/{id:int}", path_params={"id": "x"}).body == b'{"missing":"/items/x"}'
    with_mw = Router(middleware=[APIKey(["k"], required=False)])
    with_mw.add_exception_handler(NotFound, lambda request, exc: "gone")
    with_mw.get("/items/{id:int}")(lambda id: {"id": id})
    assert call(with_mw, "/items/x", template="/items/{id:int}", path_params={"id": "x"}).body == b"gone"


def test_inner_router_handlers_take_precedence():
    outer, inner = Router(), Router(prefix="/inner")
    outer.add_exception_handler(Conflict, lambda request, exc: "outer")
    inner.add_exception_handler(Conflict, lambda request, exc: "inner")

    def raises():
        raise Conflict()

    outer.get("/a")(raises)
    inner.get("/b")(raises)
    outer.include(inner)
    assert call(outer, "/a").body == b"outer"
    assert call(outer, "/inner/b").body == b"inner"
    # handlers apply only to the router's routes and those it includes
    alone = Router()
    alone.get("/c")(raises)
    with pytest.raises(Conflict):
        call(alone, "/c")


def test_handler_raising_http_exception():
    router = Router()

    def reraise(request, exc):
        raise HTTPException(418, "teapot")

    router.add_exception_handler(Conflict, reraise)

    @router.get("/t")
    def raises():
        raise Conflict()

    assert (call(router, "/t").status, call(router, "/t").body) == (418, b"teapot")


def test_middleware_errors_without_handlers_propagate():
    async def broken(request, call_next):
        raise ValueError("broken middleware")

    router = Router(middleware=[broken])
    router.get("/t")(lambda: "unreachable")
    with pytest.raises(ValueError, match="broken middleware"):
        call(router, "/t")
    # a sync handler may return an awaitable, as a sync route handler may
    handled = Router(middleware=[broken])

    async def later(request, exc):
        return f"handled {exc}"

    handled.add_exception_handler(ValueError, lambda request, exc: later(request, exc))
    handled.get("/t")(lambda: "unreachable")
    assert call(handled, "/t").body == b"handled broken middleware"


def test_invalid_keys():
    with pytest.raises(TypeError):
        Router().add_exception_handler("401", lambda request, exc: None)  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError):
        Router().add_exception_handler(BaseException, lambda request, exc: None)  # ty: ignore[invalid-argument-type]
