# Handling errors

These guides show how to send error responses and how to turn exceptions into responses. [Exceptions](../reference/errors.md) lists the exception classes and how handlers are chosen.

## How to return an error from anywhere in a request

Raise an `HTTPException` subclass from a handler or middleware. A string detail becomes the text body; any other detail is sent as JSON:

```python
from baseroute import NotFound, TooManyRequests

ITEMS = {1: "widget"}


@router.get("/catalog/{item_id:int}")
def get_catalog_item(item_id: int):
    if item_id not in ITEMS:
        raise NotFound({"error": f"no item {item_id}"})
    return {"id": item_id, "name": ITEMS[item_id]}


@router.get("/expensive")
def expensive():
    raise TooManyRequests("slow down", headers={"retry-after": "30"})
```

For a status without a named class, raise `HTTPException(status, detail)`. Middleware outside the raising point still sees the error response, so headers added by middleware are still sent.

## How to turn your own exceptions into responses

Register a handler for the exception class on the router. It receives the request and the exception and returns a response, or anything a route handler may return:

```python
from baseroute import JSONResponse, Request


class OutOfStock(Exception):
    def __init__(self, item: str):
        self.item = item


@router.exception_handler(OutOfStock)
def out_of_stock(request: Request, exc: OutOfStock):
    return JSONResponse({"error": f"{exc.item} is out of stock"}, status=409)


@router.post("/orders")
def place_order(item: str):
    raise OutOfStock(item)
```

The handler also answers subclasses of `OutOfStock`, and covers the routers included in `router` too. A router's own handler for the same class takes precedence.

## How to send browsers to a login page on 401

Register a handler for the status code. It answers every `HTTPException` with that status, including those raised by authentication middleware such as `APIKey` or by a required `Identity` parameter:

```python
from baseroute import RedirectResponse


@router.exception_handler(401)
def to_login(request: Request, exc):
    if "text/html" in request.headers.get("accept", ""):
        return RedirectResponse(f"/login?next={request.url.path}", status=303)
    return exc.to_response()
```
