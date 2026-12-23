"""Route matching for the plain ASGI and WSGI apps, which have no framework to route for them."""

import re
from collections.abc import Awaitable, Callable, Coroutine
from typing import Any

from ..exceptions import MethodNotAllowed, NotFound
from ..responses import Response
from ..router import CompiledRoute, CompiledWebSocket

Call = Callable[[Any], Coroutine[Any, Any, Any]]


class Routes:
    """Finds the route for a path in registration order, like Starlette. Path values are passed on as strings; the route converts them."""

    def __init__(
        self,
        routes: list[CompiledRoute],
        sockets: list[CompiledWebSocket],
        wrap: Callable[[Any], Any],
        respond: Callable[[Response, Any], Awaitable[Any]],
        json: Callable[[Any, Any], Any],
    ):
        self._http = [(re.compile(r.pattern.render("regex")).fullmatch, r.direct(wrap, respond, json)) for r in routes]
        self._sockets = [(re.compile(s.pattern.render("regex")).fullmatch, s) for s in sockets]

    def http(self, method: str, path: str) -> tuple[Call, dict[str, str]] | Response:
        """The call for `method` on `path` and its path values, or a 404 or 405 response."""
        allowed: list[str] = []
        for match, calls in self._http:
            m = match(path)
            if m is None:
                continue
            call = calls.get(method)
            if call is not None:
                return call, m.groupdict()
            allowed += [k for k in calls if k not in allowed]
        if allowed:
            return MethodNotAllowed(headers={"allow": ", ".join(allowed)}).to_response()
        return NotFound().to_response()

    def websocket(self, path: str) -> tuple[CompiledWebSocket, dict[str, str]] | None:
        for match, socket in self._sockets:
            m = match(path)
            if m is not None:
                return socket, m.groupdict()
        return None
