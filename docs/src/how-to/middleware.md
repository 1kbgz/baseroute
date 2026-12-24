# Middleware

These guides show how to run code around routes: on one route, on cross-origin requests, on websockets, or on every response. [Middleware](../reference/middleware.md) lists the order middleware runs in and the built-in middleware. For authentication middleware, see [Authentication](authentication.md).

## How to add middleware to a single route

Pass `middleware=` to the route decorator. Route middleware runs inside the router's middleware. This example uses the `TokenAuth` class from [How to write your own authentication middleware](authentication.md#how-to-write-your-own-authentication-middleware):

```python
@router.get("/reports/{report_id:int}", middleware=[TokenAuth()])
def get_report(report_id: int, identity: Identity):
    return {"report": report_id, "owner": identity.subject}
```

`websocket` accepts `middleware=` as well.

## How to allow cross-origin requests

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

## How to check websockets with a function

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

## How to change every response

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
