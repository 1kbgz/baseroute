"""Hand a FileResponse to an ASGI server that sends files itself."""

import os
from collections.abc import Awaitable, Callable
from typing import Any

from ..responses import FileResponse

PATHSEND = "http.response.pathsend"


def pathsend(response: FileResponse) -> Callable[[Any, Any, Any], Awaitable[None]]:
    """An ASGI app sending `response` with the `http.response.pathsend` extension. Use it only when the scope lists that extension."""
    headers = [(k.encode("latin-1"), v.encode("latin-1")) for k, v in response.headers.multi_items()]
    path = os.path.abspath(response.path)

    async def app(scope: Any, receive: Any, send: Any) -> None:
        await send({"type": "http.response.start", "status": response.status, "headers": headers})
        if scope["method"] == "HEAD":
            await send({"type": "http.response.body", "body": b""})
        else:
            await send({"type": PATHSEND, "path": path})

    return app
