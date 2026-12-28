__version__ = "0.1.1"

from .auth import APIKey, BasicAuth, OAuthBearer, requires_scopes
from .background import BackgroundTasks
from .baseroute import PathPattern
from .connection import Connection, Identity
from .datastructures import URL, Address, FormData, Headers, QueryParams, UploadFile
from .exceptions import *
from .login import OAuthLogin
from .mcp import current_request
from .middleware import CORS, MaxBodySize, Middleware
from .openapi import OpenAPI
from .params import Body, Cookie, File, Form, Header, Path, Query
from .requests import Request
from .responses import (
    EventSourceResponse,
    FileResponse,
    HTMLResponse,
    JSONResponse,
    PlainTextResponse,
    RedirectResponse,
    Response,
    ServerSentEvent,
    StreamingResponse,
)
from .router import Router
from .sessions import MemorySessionStore, Sessions, SessionStore
from .status import HTTPStatus, Method, WebSocketClose
from .websocket import WebSocket


def apply(router: Router, app, *, openapi: OpenAPI | None = None, native_json: bool = False):
    """Register every route in `router` on `app` and return the app."""
    return router.apply(app, openapi=openapi, native_json=native_json)


def asgi(router: Router, *, openapi: OpenAPI | None = None):
    """An ASGI app serving every route in `router`, without a framework."""
    return router.asgi(openapi=openapi)


def wsgi(router: Router, *, openapi: OpenAPI | None = None):
    """A WSGI app serving every route in `router`, without a framework."""
    return router.wsgi(openapi=openapi)
