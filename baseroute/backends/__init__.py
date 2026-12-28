import importlib
from typing import TYPE_CHECKING, Any

from ..mcp import shutdown_hook

if TYPE_CHECKING:
    from ..openapi import OpenAPI
    from ..router import Router

__all__ = ("apply", "asgi", "backend_for", "wsgi")

# top-level package of the app's class (or a base class) -> backend module
_BACKENDS = {
    "fastapi": "starlette",
    "starlette": "starlette",
    "flask": "flask",
    "quart": "quart",
    "tornado": "tornado",
    "robyn": "robyn",
    "falcon": "falcon",
    "aiohttp": "aiohttp",
    "litestar": "litestar",
}


def backend_for(app: Any) -> str:
    for cls in type(app).__mro__:
        name = _BACKENDS.get(cls.__module__.partition(".")[0])
        if name:
            return name
    raise TypeError(f"baseroute does not know how to apply routes to {type(app).__name__}; expected one of {sorted(_BACKENDS)}")


def apply(router: "Router", app: Any, openapi: "OpenAPI | None" = None, *, native_json: bool = False) -> Any:
    module = importlib.import_module(f"{__name__}.{backend_for(app)}")
    routes, sockets = router.compile()
    mounts = router.compile_mounts()
    if mounts:
        if not hasattr(module, "mount"):
            raise TypeError(
                f"{type(app).__name__} cannot serve mounted ASGI apps; mounts need FastAPI, Starlette, Quart, Litestar or falcon.asgi.App"
            )
        # registered first, so a mount takes the paths under it from the routes on every framework
        module.mount(app, mounts)
    # frameworks with their own OpenAPI document get the routes merged into it
    merge = getattr(module, "merge_openapi", None)
    if not (merge is not None and merge(app, routes)) and openapi is not None:
        routes = routes + openapi.router(routes).compile()[0]
    if native_json and module.__name__.endswith(".robyn"):
        module.apply(app, routes, sockets, native_json=True)
    else:
        module.apply(app, routes, sockets)
    # Tornado has no shutdown hook, and on WSGI the MCP servers stop at interpreter exit
    if (hook := shutdown_hook(routes)) is not None and hasattr(module, "on_shutdown"):
        module.on_shutdown(app, hook)
    return app


def _with_docs(router: "Router", openapi: "OpenAPI | None") -> tuple[list, list]:
    routes, sockets = router.compile()
    if openapi is not None:
        routes = routes + openapi.router(routes).compile()[0]
    return routes, sockets


def asgi(router: "Router", openapi: "OpenAPI | None" = None) -> Any:
    from .plain_asgi import app

    routes, sockets = _with_docs(router, openapi)
    return app(routes, sockets, router.compile_mounts(), shutdown_hook(routes))


def wsgi(router: "Router", openapi: "OpenAPI | None" = None) -> Any:
    from .plain_wsgi import app

    routes, sockets = _with_docs(router, openapi)
    if sockets:
        raise TypeError("WSGI has no websockets; serve websocket routes with router.asgi() and an ASGI server")
    if router.compile_mounts():
        raise TypeError("mounts are ASGI apps; serve them with router.asgi() and an ASGI server")
    return app(routes)
