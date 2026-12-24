"""In-process timings of the work baseroute adds to every request. Run with `make benchmark`."""

import msgspec
import pytest
from pydantic import BaseModel

from baseroute import Request, Router
from baseroute.baseroute import PathPattern
from baseroute.responses import to_response
from baseroute.signature import Signature

pytestmark = pytest.mark.ci

BODY = b'{"name":"widget","price":9.5}'
HEADERS = [("host", "127.0.0.1:8000"), ("user-agent", "bench"), ("accept", "*/*"), ("content-type", "application/json"), ("content-length", "29")]
URL = "http://127.0.0.1:8000/items/42?q=blue"


class Item(BaseModel):
    name: str
    price: float


class ItemStruct(msgspec.Struct):
    name: str
    price: float


async def update_item(item_id: int, item: Item, q: str = ""):
    return {"id": item_id, "q": q, "name": item.name, "price": item.price}


async def update_struct(item_id: int, item: ItemStruct, q: str = ""):
    return {"id": item_id, "q": q, "name": item.name, "price": item.price}


async def plain():
    return {"message": "hello"}


def run(coro):
    """Run a coroutine that never suspends, without the cost of an event loop."""
    try:
        coro.send(None)
    except StopIteration as e:
        return e.value
    raise RuntimeError("coroutine suspended")


def test_path_convert(benchmark):
    pattern = PathPattern("/users/{user_id:int}/items/{item_id:uuid}")
    raw = {"user_id": "42", "item_id": "6f1c2a8e-3b5d-4c1e-9f0a-2d7b8e4c6a10"}
    assert benchmark(pattern.convert, raw) is not None


def test_request(benchmark):
    benchmark(lambda: Request("PUT", URL, path_params={"item_id": "42"}, headers=HEADERS, body=BODY))


def test_pydantic_alone(benchmark):
    """What validating the body costs without baseroute, for comparison with bind."""
    benchmark(Item.model_validate_json, BODY)


def _bind(benchmark, handler):
    signature = Signature(handler, {"item_id"}, Request)

    def fresh_request():
        # a new request each round, so nothing parsed by the previous round is reused
        return (Request("PUT", URL, path_params={"item_id": 42}, headers=HEADERS, body=BODY),), {}

    return benchmark.pedantic(lambda request: run(signature.bind(request)), setup=fresh_request, rounds=20000)


def test_bind(benchmark):
    assert _bind(benchmark, update_item) == {"item_id": 42, "item": Item(name="widget", price=9.5), "q": "blue"}


def test_bind_msgspec(benchmark):
    assert _bind(benchmark, update_struct) == {"item_id": 42, "item": ItemStruct(name="widget", price=9.5), "q": "blue"}


def _dispatcher(path, handler, method):
    router = Router()
    router.route(path, [method])(handler)
    return router.compile()[0][0].dispatch


def test_dispatch_plain(benchmark):
    dispatch = _dispatcher("/plain", plain, "GET")
    response = benchmark(lambda: run(dispatch(Request("GET", "http://127.0.0.1:8000/plain", headers=HEADERS[:3]))))
    assert response.status == 200


def test_dispatch_params_and_body(benchmark):
    dispatch = _dispatcher("/items/{item_id:int}", update_item, "PUT")
    response = benchmark(lambda: run(dispatch(Request("PUT", URL, path_params={"item_id": "42"}, headers=HEADERS, body=BODY))))
    assert response.status == 200


def test_response(benchmark):
    response = benchmark(to_response, {"id": 42, "q": "blue", "name": "widget", "price": 9.5})
    assert response.body == b'{"id":42,"q":"blue","name":"widget","price":9.5}'
