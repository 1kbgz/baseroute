from collections.abc import Mapping
from http import HTTPStatus
from typing import Any

from .status import WebSocketClose

__all__ = (
    "BadGateway",
    "BadRequest",
    "Conflict",
    "Forbidden",
    "GatewayTimeout",
    "Gone",
    "HTTPException",
    "InternalServerError",
    "MethodNotAllowed",
    "NotAcceptable",
    "NotFound",
    "PayloadTooLarge",
    "RequestValidationError",
    "ServiceUnavailable",
    "TooManyRequests",
    "Unauthorized",
    "UnprocessableContent",
    "UnsupportedMediaType",
    "WebSocketDisconnect",
    "WebSocketException",
)


class HTTPException(Exception):
    """Raise from a handler or middleware to respond with `status`.

    A string `detail` becomes a text body; any other value is sent as JSON. The default detail is the status phrase.
    """

    status: int = 500

    def __init__(self, status: int | None = None, detail: Any = None, headers: Mapping[str, str] | None = None):
        if status is not None:
            self.status = status
        self.detail = HTTPStatus(self.status).phrase if detail is None else detail
        self.headers = dict(headers or {})
        super().__init__(self.status, self.detail)

    def to_response(self):
        from .responses import JSONResponse, PlainTextResponse

        if isinstance(self.detail, str):
            return PlainTextResponse(self.detail, self.status, self.headers)
        return JSONResponse(self.detail, self.status, self.headers)


class _StatusError(HTTPException):
    def __init__(self, detail: Any = None, headers: Mapping[str, str] | None = None):
        super().__init__(None, detail, headers)


class BadRequest(_StatusError):
    status = 400


class Unauthorized(_StatusError):
    status = 401


class Forbidden(_StatusError):
    status = 403


class NotFound(_StatusError):
    status = 404


class MethodNotAllowed(_StatusError):
    status = 405


class NotAcceptable(_StatusError):
    status = 406


class Conflict(_StatusError):
    status = 409


class Gone(_StatusError):
    status = 410


class PayloadTooLarge(_StatusError):
    status = 413


class UnsupportedMediaType(_StatusError):
    status = 415


class UnprocessableContent(_StatusError):
    status = 422


class RequestValidationError(UnprocessableContent):
    """Raised when request parameters or the body fail validation. The response is `{"detail": errors}`."""

    def __init__(self, errors: list[dict[str, Any]]):
        self.errors = errors
        super().__init__(errors)

    def to_response(self):
        from .responses import JSONResponse

        return JSONResponse({"detail": self.errors}, self.status, self.headers)


class TooManyRequests(_StatusError):
    status = 429


class InternalServerError(_StatusError):
    status = 500


class BadGateway(_StatusError):
    status = 502


class ServiceUnavailable(_StatusError):
    status = 503


class GatewayTimeout(_StatusError):
    status = 504


class WebSocketDisconnect(Exception):
    """Raised by websocket receives and sends once the client has gone away."""

    def __init__(self, code: int = WebSocketClose.NORMAL, reason: str = ""):
        self.code = code
        self.reason = reason
        super().__init__(code, reason)


class WebSocketException(Exception):
    """Raise from a websocket handler to close the connection with `code` and `reason`."""

    def __init__(self, code: int = WebSocketClose.POLICY_VIOLATION, reason: str = ""):
        self.code = code
        self.reason = reason
        super().__init__(code, reason)
