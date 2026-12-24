# Exceptions

`HTTPException(status=None, detail=None, headers=None)` produces an error response when raised from a handler or middleware. A `str` detail is sent as text, other values as JSON, and the default detail is the status phrase. `to_response()` returns the response.

Subclasses take `(detail=None, headers=None)`:

| Class                  | Status |
| ---------------------- | ------ |
| `BadRequest`           | 400    |
| `Unauthorized`         | 401    |
| `Forbidden`            | 403    |
| `NotFound`             | 404    |
| `MethodNotAllowed`     | 405    |
| `NotAcceptable`        | 406    |
| `Conflict`             | 409    |
| `Gone`                 | 410    |
| `PayloadTooLarge`      | 413    |
| `UnsupportedMediaType` | 415    |
| `UnprocessableContent` | 422    |
| `TooManyRequests`      | 429    |
| `InternalServerError`  | 500    |
| `BadGateway`           | 502    |
| `ServiceUnavailable`   | 503    |
| `GatewayTimeout`       | 504    |

`RequestValidationError(errors)`: a 422 `UnprocessableContent` raised when handler parameters fail validation. `errors` is the list of errors, and the response body is `{"detail": errors}`. See [Handlers](handlers.md).

`WebSocketException(code=1008, reason="")`: raised from a websocket handler, closes the connection with `code` and `reason`.

`WebSocketDisconnect(code=1000, reason="")`: raised by websocket receives and sends after the client disconnects.

Exceptions of other types propagate to the framework, which handles them as unhandled errors.

## Exception handlers

A key registered with `exception_handler` or `add_exception_handler` is an exception class or a status code. For an exception raised by a handler, by middleware, or by a failed path conversion (`NotFound`), the handler used is:

1. for an `HTTPException`, the one registered for its `status`;
1. otherwise the one registered for the nearest class in the exception's method resolution order, so a handler for a class also answers its subclasses.

The handler is called with the request and the exception. It is sync or async (a sync one runs where a sync route handler would; see [Handlers](handlers.md)), and its return value is converted like a route handler's. An `HTTPException` it raises becomes the response. An `HTTPException` with no matching handler becomes its usual response, and any other exception with no matching handler propagates to the framework as it would without handlers.

A router's handlers apply to its own routes and those of routers included in it, and a handler registered on an included router takes precedence over one for the same key on a router that includes it. An exception from a route handler is answered before the route's middleware sees the response, as in Starlette, and middleware can still change that response. Exception handlers cover HTTP routes only: websocket routes, mounted apps, and requests that match no route are not affected.

## Status enums

| Name             | Description                                                                                                                                                                                                                                                                                                                                                                |
| ---------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `HTTPStatus`     | Re-export of `http.HTTPStatus`.                                                                                                                                                                                                                                                                                                                                            |
| `Method`         | `StrEnum` of `GET`, `HEAD`, `POST`, `PUT`, `PATCH`, `DELETE`, `OPTIONS`, `TRACE`, `CONNECT`.                                                                                                                                                                                                                                                                               |
| `WebSocketClose` | `IntEnum` of close codes: `NORMAL` (1000), `GOING_AWAY` (1001), `PROTOCOL_ERROR` (1002), `UNSUPPORTED_DATA` (1003), `NO_STATUS` (1005), `ABNORMAL` (1006), `INVALID_PAYLOAD` (1007), `POLICY_VIOLATION` (1008), `MESSAGE_TOO_BIG` (1009), `MANDATORY_EXTENSION` (1010), `INTERNAL_ERROR` (1011), `SERVICE_RESTART` (1012), `TRY_AGAIN_LATER` (1013), `BAD_GATEWAY` (1014). |
