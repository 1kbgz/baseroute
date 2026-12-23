import asyncio

import pytest

from baseroute import FormData, MaxBodySize, Request, Router


class Chunks:
    """An async iterable over `data` in small chunks, counting the bytes taken from it."""

    def __init__(self, data: bytes, size: int = 4):
        self.data = data
        self.size = size
        self.taken = 0

    async def __aiter__(self):
        for i in range(0, len(self.data), self.size):
            chunk = self.data[i : i + self.size]
            self.taken += len(chunk)
            yield chunk


def build(limit: int = 10) -> Router:
    router = Router(middleware=[MaxBodySize(limit)])

    @router.post("/body")
    async def body(request: Request):
        return {"size": len(await request.body())}

    @router.post("/bytes")
    def as_bytes(data: bytes):
        return {"size": len(data)}

    @router.post("/stream")
    async def stream(request: Request):
        seen = 0
        async for chunk in request.stream():
            seen += len(chunk)
        return {"size": seen}

    @router.post("/form")
    async def form(request: Request):
        return dict(await request.form())

    @router.post("/ignore")
    def ignore():
        return "not read"

    uploads = Router(middleware=[MaxBodySize(100)])

    @uploads.post("/upload")
    async def upload(request: Request):
        return {"size": len(await request.body())}

    router.include(uploads)
    return router


def post(router: Router, path: str, data: bytes, *, content_length: bool = True, content_type: str = "application/octet-stream", source=None):
    routes = {r.pattern.template: r for r in router.compile()[0]}
    headers = {"content-type": content_type, **({"content-length": str(len(data))} if content_length else {})}
    request = Request("POST", path, headers=headers, stream=source if source is not None else Chunks(data))
    return asyncio.run(routes[path].dispatch(request))


@pytest.mark.parametrize("path", ["/body", "/bytes", "/stream"])
def test_bodies_up_to_the_limit_are_read(path):
    response = post(build(), path, b"x" * 10)
    assert (response.status, response.body) == (200, b'{"size":10}')


@pytest.mark.parametrize("path", ["/body", "/bytes", "/stream"])
def test_content_length_over_the_limit_is_refused_before_reading(path):
    source = Chunks(b"x" * 11)
    response = post(build(), path, b"x" * 11, source=source)
    assert (response.status, response.body) == (413, b"request body is larger than 10 bytes")
    assert source.taken == 0


@pytest.mark.parametrize("path", ["/body", "/bytes", "/stream"])
def test_body_without_content_length_is_refused_once_over(path):
    source = Chunks(b"x" * 1000)
    response = post(build(), path, b"x" * 1000, content_length=False, source=source)
    assert response.status == 413
    # reading stops at the chunk that crosses the limit
    assert source.taken == 12


def test_buffered_body_and_forms():
    router = build()
    routes = {r.pattern.template: r for r in router.compile()[0]}
    # a body the framework read already, as Tornado and Robyn give it
    buffered = asyncio.run(routes["/body"].dispatch(Request("POST", "/body", body=b"x" * 11)))
    assert buffered.status == 413
    assert post(router, "/form", b"a=1&b=2", content_type="application/x-www-form-urlencoded").status == 200
    assert post(router, "/form", b"a=1&b=22222", content_type="application/x-www-form-urlencoded").status == 413
    # a form the framework parsed itself, as Robyn does for multipart, is checked by its content-length
    parsed = Request("POST", "/form", headers={"content-length": "11"}, form=FormData([("a", "1")]))
    assert asyncio.run(routes["/form"].dispatch(parsed)).status == 413


def test_unread_bodies_and_the_innermost_limit():
    router = build()
    # nothing is refused unless the body is read
    assert post(router, "/ignore", b"x" * 1000).status == 200
    # a route under a larger MaxBodySize uses that limit
    assert post(router, "/upload", b"x" * 100).status == 200
    assert post(router, "/upload", b"x" * 101).status == 413


def test_invalid_limit():
    with pytest.raises(ValueError):
        MaxBodySize(-1)
