__version__ = "0.1.0"

from .baseroute import PathPattern
from .messages import Headers, HTMLResponse, HTTPException, JSONResponse, QueryParams, Request, Response
from .router import Router
from .websocket import WebSocket, WebSocketDisconnect


def apply(router: Router, app):
    """Register every route in `router` on `app` and return the app."""
    return router.apply(app)
