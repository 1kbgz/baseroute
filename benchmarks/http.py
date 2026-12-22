"""Compare the same four endpoints written natively and with baseroute, over HTTP, on each framework.

Run from the repository root: `python -m benchmarks.http [--frameworks fastapi flask] [--duration 10] [--concurrency 64]`.
Each app runs in its own server subprocess. Load comes from `oha` when it is on PATH, otherwise from a
slower in-process httpx2 client that measures the client as much as the server.
"""

import argparse
import asyncio
import json
import shutil
import socket
import statistics
import subprocess
import sys
import time
from pathlib import Path

from pydantic import BaseModel, ValidationError

from baseroute import Router

ROOT = Path(__file__).parent.parent
BODY = '{"name":"widget","price":9.5}'
ENDPOINTS = {
    "GET /plain": ("GET", "/plain", None),
    "GET /items/{id}?q": ("GET", "/items/42?q=blue", None),
    "POST /items": ("POST", "/items", BODY),
    "GET /large": ("GET", "/large", None),
}
# a response big enough for JSON encoding to show: 100 items of mixed types
LARGE = {
    "items": [{"id": i, "name": f"item {i}", "price": i * 1.25, "tags": ["red", "large", f"tag{i % 7}"], "in_stock": i % 2 == 0} for i in range(100)]
}


class Item(BaseModel):
    name: str
    price: float


def _errors(e: ValidationError) -> dict:
    return {"detail": e.errors(include_url=False, include_context=False)}


def router() -> Router:
    router = Router()

    @router.get("/plain")
    async def plain():
        return {"message": "hello"}

    @router.get("/items/{item_id:int}")
    async def get_item(item_id: int, q: str = ""):
        return {"id": item_id, "q": q}

    @router.post("/items")
    async def create_item(item: Item):
        return item.model_dump()

    @router.get("/large")
    async def large():
        return LARGE

    return router


def fastapi(native: bool):
    from fastapi import FastAPI

    app = FastAPI()
    if not native:
        return router().apply(app)

    @app.get("/plain")
    async def plain():
        return {"message": "hello"}

    @app.get("/items/{item_id}")
    async def get_item(item_id: int, q: str = ""):
        return {"id": item_id, "q": q}

    @app.post("/items")
    async def create_item(item: Item):
        return item.model_dump()

    @app.get("/large")
    async def large():
        return LARGE

    return app


def starlette(native: bool):
    from starlette.applications import Starlette
    from starlette.responses import JSONResponse
    from starlette.routing import Route

    if not native:
        return router().apply(Starlette())

    async def plain(request):
        return JSONResponse({"message": "hello"})

    async def get_item(request):
        return JSONResponse({"id": request.path_params["item_id"], "q": request.query_params.get("q", "")})

    async def create_item(request):
        try:
            item = Item.model_validate_json(await request.body())
        except ValidationError as e:
            return JSONResponse(_errors(e), 422)
        return JSONResponse(item.model_dump())

    async def large(request):
        return JSONResponse(LARGE)

    routes = [Route("/plain", plain), Route("/items/{item_id:int}", get_item), Route("/items", create_item, methods=["POST"]), Route("/large", large)]
    return Starlette(routes=routes)


def flask(native: bool):
    from flask import Flask, request

    app = Flask(__name__)
    if not native:
        return router().apply(app)

    @app.get("/plain")
    def plain():
        return {"message": "hello"}

    @app.get("/items/<int:item_id>")
    def get_item(item_id):
        return {"id": item_id, "q": request.args.get("q", "")}

    @app.post("/items")
    def create_item():
        try:
            item = Item.model_validate_json(request.get_data())
        except ValidationError as e:
            return _errors(e), 422
        return item.model_dump()

    @app.get("/large")
    def large():
        return LARGE

    return app


def quart(native: bool):
    from quart import Quart, request

    app = Quart(__name__)
    if not native:
        return router().apply(app)

    @app.get("/plain")
    async def plain():
        return {"message": "hello"}

    @app.get("/items/<int:item_id>")
    async def get_item(item_id):
        return {"id": item_id, "q": request.args.get("q", "")}

    @app.post("/items")
    async def create_item():
        try:
            item = Item.model_validate_json(await request.get_data())
        except ValidationError as e:
            return _errors(e), 422
        return item.model_dump()

    @app.get("/large")
    async def large():
        return LARGE

    return app


def tornado(native: bool):
    from tornado.web import Application, RequestHandler

    if not native:
        return router().apply(Application())

    class Plain(RequestHandler):
        async def get(self):  # ty: ignore[incompatible-mutable-override]
            self.write({"message": "hello"})

    class GetItem(RequestHandler):
        async def get(self, item_id):  # ty: ignore[incompatible-mutable-override]
            self.write({"id": int(item_id), "q": self.get_argument("q", "")})

    class CreateItem(RequestHandler):
        async def post(self):  # ty: ignore[incompatible-mutable-override]
            try:
                item = Item.model_validate_json(self.request.body)
            except ValidationError as e:
                self.set_status(422)
                self.write(_errors(e))
                return
            self.write(item.model_dump())

    class Large(RequestHandler):
        async def get(self):  # ty: ignore[incompatible-mutable-override]
            self.write(LARGE)

    return Application([(r"/plain", Plain), (r"/items/([0-9]+)", GetItem), (r"/items", CreateItem), (r"/large", Large)])


def robyn(native: bool):
    from robyn import Response, Robyn
    from robyn.argument_parser import Config

    config = Config()
    config.log_level = "WARN"
    app = Robyn(__file__, config=config)
    if not native:
        return router().apply(app)

    @app.get("/plain")
    async def plain(request):
        return {"message": "hello"}

    @app.get("/items/:item_id")
    async def get_item(request):
        return {"id": int(request.path_params["item_id"]), "q": request.query_params.get("q", "")}

    @app.post("/items")
    async def create_item(request):
        try:
            item = Item.model_validate_json(request.body)
        except ValidationError as e:
            return Response(422, {"content-type": "application/json"}, json.dumps(_errors(e)))
        return item.model_dump()

    @app.get("/large")
    async def large(request):
        return LARGE

    return app


def falcon(native: bool):
    import falcon

    app = falcon.App()
    if not native:
        return router().apply(app)

    class Plain:
        def on_get(self, req, resp):
            resp.media = {"message": "hello"}

    class GetItem:
        def on_get(self, req, resp, item_id):
            resp.media = {"id": item_id, "q": req.get_param("q", default="")}

    class CreateItem:
        def on_post(self, req, resp):
            try:
                item = Item.model_validate_json(req.bounded_stream.read())
            except ValidationError as e:
                resp.status, resp.media = 422, _errors(e)
                return
            resp.media = item.model_dump()

    class Large:
        def on_get(self, req, resp):
            resp.media = LARGE

    app.add_route("/plain", Plain())
    app.add_route("/items/{item_id:int}", GetItem())
    app.add_route("/items", CreateItem())
    app.add_route("/large", Large())
    return app


def falcon_asgi(native: bool):
    import falcon.asgi

    app = falcon.asgi.App()
    if not native:
        return router().apply(app)

    class Plain:
        async def on_get(self, req, resp):
            resp.media = {"message": "hello"}

    class GetItem:
        async def on_get(self, req, resp, item_id):
            resp.media = {"id": item_id, "q": req.get_param("q", default="")}

    class CreateItem:
        async def on_post(self, req, resp):
            try:
                item = Item.model_validate_json(await req.bounded_stream.read())
            except ValidationError as e:
                resp.status, resp.media = 422, _errors(e)
                return
            resp.media = item.model_dump()

    class Large:
        async def on_get(self, req, resp):
            resp.media = LARGE

    app.add_route("/plain", Plain())
    app.add_route("/items/{item_id:int}", GetItem())
    app.add_route("/items", CreateItem())
    app.add_route("/large", Large())
    return app


def aiohttp(native: bool):
    from aiohttp import web

    if not native:
        return router().apply(web.Application())

    async def plain(request):
        return web.json_response({"message": "hello"})

    async def get_item(request):
        return web.json_response({"id": int(request.match_info["item_id"]), "q": request.query.get("q", "")})

    async def create_item(request):
        try:
            item = Item.model_validate_json(await request.read())
        except ValidationError as e:
            return web.json_response(_errors(e), status=422)
        return web.json_response(item.model_dump())

    async def large(request):
        return web.json_response(LARGE)

    app = web.Application()
    app.router.add_get("/plain", plain)
    app.router.add_get(r"/items/{item_id:\d+}", get_item)
    app.router.add_post("/items", create_item)
    app.router.add_get("/large", large)
    return app


def litestar(native: bool):
    from litestar import Litestar, get, post

    if not native:
        return router().apply(Litestar())

    @get("/plain")
    async def plain() -> dict:
        return {"message": "hello"}

    @get("/items/{item_id:int}")
    async def get_item(item_id: int, q: str = "") -> dict:
        return {"id": item_id, "q": q}

    @post("/items", status_code=200)
    async def create_item(data: Item) -> Item:
        return data

    @get("/large")
    async def large() -> dict:
        return LARGE

    return Litestar([plain, get_item, create_item, large])


def uvicorn(app, port: int) -> None:
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning", access_log=False)


def gunicorn(app, port: int) -> None:
    from gunicorn.app.base import BaseApplication
    from gunicorn.config import Config

    class Server(BaseApplication):
        def load_config(self):
            self.cfg = Config()
            self.cfg.set("bind", f"127.0.0.1:{port}")
            self.cfg.set("loglevel", "warning")

        def load(self):
            return app

    Server().run()


def tornado_server(app, port: int) -> None:
    async def main():
        app.listen(port, "127.0.0.1")
        await asyncio.Event().wait()

    asyncio.run(main())


def robyn_server(app, port: int) -> None:
    app.start(host="127.0.0.1", port=port)


def aiohttp_server(app, port: int) -> None:
    from aiohttp import web

    web.run_app(app, host="127.0.0.1", port=port, print=None, access_log=None)


# framework -> (app factory taking native=True/False, function that serves the app on a port, server name for the report)
FRAMEWORKS = {
    "fastapi": (fastapi, uvicorn, "uvicorn"),
    "starlette": (starlette, uvicorn, "uvicorn"),
    "flask": (flask, gunicorn, "gunicorn, one sync worker"),
    "quart": (quart, uvicorn, "uvicorn"),
    "tornado": (tornado, tornado_server, "tornado"),
    "robyn": (robyn, robyn_server, "robyn"),
    "falcon": (falcon, gunicorn, "gunicorn, one sync worker"),
    "falcon-asgi": (falcon_asgi, uvicorn, "uvicorn"),
    "aiohttp": (aiohttp, aiohttp_server, "aiohttp"),
    "litestar": (litestar, uvicorn, "uvicorn"),
}


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _start(framework: str, variant: str) -> tuple[subprocess.Popen, int]:
    port = _free_port()
    cmd = [sys.executable, "-m", "benchmarks.http", "serve", framework, variant, str(port)]
    proc = subprocess.Popen(cmd, cwd=ROOT, stdout=subprocess.DEVNULL)
    deadline = time.monotonic() + 30
    while True:
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            return proc, port
        except OSError:
            if proc.poll() is not None or time.monotonic() > deadline:
                proc.kill()
                raise RuntimeError(f"{framework} {variant} server did not start") from None
            time.sleep(0.1)


def _stop(proc: subprocess.Popen) -> None:
    proc.terminate()
    try:
        proc.wait(5)
    except subprocess.TimeoutExpired:
        proc.kill()


def _check(port: int) -> dict[str, object]:
    """Fetch each endpoint once, so both variants can be compared for the same status and JSON body."""
    import httpx2

    with httpx2.Client(base_url=f"http://127.0.0.1:{port}") as client:
        out = {}
        for name, (method, path, body) in ENDPOINTS.items():
            r = client.request(method, path, content=body, headers={"content-type": "application/json"} if body else None)
            out[name] = (r.status_code, r.json())
        return out


def _oha(oha: str, url: str, method: str, body: str | None, duration: float, concurrency: int) -> tuple[float, float, float]:
    cmd = [oha, "-z", f"{duration}s", "-w", "-c", str(concurrency), "--no-tui", "--output-format", "json", "-m", method, url]
    if body is not None:
        cmd += ["-d", body, "-T", "application/json"]
    result = json.loads(subprocess.run(cmd, check=True, capture_output=True, text=True).stdout)
    codes = result["statusCodeDistribution"]
    if set(codes) != {"200"} or result["errorDistribution"]:
        raise RuntimeError(f"{method} {url}: status codes {codes}, errors {result['errorDistribution']}")
    latency = result["latencyPercentiles"]
    return result["summary"]["requestsPerSec"], latency["p50"] * 1000, latency["p99"] * 1000


def _httpx2(url: str, method: str, body: str | None, duration: float, concurrency: int) -> tuple[float, float, float]:
    import httpx2

    async def main() -> tuple[float, float, float]:
        latencies: list[float] = []
        limits = httpx2.Limits(max_connections=concurrency, max_keepalive_connections=concurrency)
        headers = {"content-type": "application/json"} if body else None
        async with httpx2.AsyncClient(limits=limits) as client:

            async def worker(deadline: float) -> None:
                while (start := time.perf_counter()) < deadline:
                    r = await client.request(method, url, content=body, headers=headers)
                    if r.status_code != 200:
                        raise RuntimeError(f"{method} {url}: status {r.status_code}")
                    latencies.append(time.perf_counter() - start)

            start = time.perf_counter()
            await asyncio.gather(*(worker(start + duration) for _ in range(concurrency)))
            elapsed = time.perf_counter() - start
        cuts = statistics.quantiles(latencies, n=100)
        return len(latencies) / elapsed, cuts[49] * 1000, cuts[98] * 1000

    return asyncio.run(main())


def _load(oha: str | None, port: int, endpoint: str, duration: float, concurrency: int) -> tuple[float, float, float]:
    method, path, body = ENDPOINTS[endpoint]
    url = f"http://127.0.0.1:{port}{path}"
    if oha is None:
        _httpx2(url, method, body, 1, concurrency)
        return _httpx2(url, method, body, duration, concurrency)
    _oha(oha, url, method, body, 1, concurrency)
    return _oha(oha, url, method, body, duration, concurrency)


def bench(frameworks: list[str], duration: float, concurrency: int) -> None:
    oha = shutil.which("oha")
    if oha is None:
        print("oha is not on PATH: using the in-process httpx2 client, which is slower than most servers here and less precise\n")
    rows = []
    for framework in frameworks:
        results, bodies = {}, {}
        for variant in ("native", "baseroute"):
            proc, port = _start(framework, variant)
            try:
                bodies[variant] = _check(port)
                for endpoint in ENDPOINTS:
                    results[variant, endpoint] = _load(oha, port, endpoint, duration, concurrency)
            finally:
                _stop(proc)
        if bodies["native"] != bodies["baseroute"]:
            raise RuntimeError(f"{framework}: native and baseroute responses differ: {bodies}")
        for endpoint in ENDPOINTS:
            (n_rps, n_p50, n_p99), (b_rps, b_p50, b_p99) = results["native", endpoint], results["baseroute", endpoint]
            print(f"{framework:12} {endpoint:20} native {n_rps:8.0f} req/s   baseroute {b_rps:8.0f} req/s", file=sys.stderr)
            rows.append(
                f"| {framework} | {endpoint} | {n_rps:,.0f} | {b_rps:,.0f} | {n_rps / b_rps - 1:+.0%} "
                f"| {n_p50:.2f} / {b_p50:.2f} | {n_p99:.2f} / {b_p99:.2f} |"
            )
    print(f"\nload: {'oha' if oha else 'httpx2 (in-process, less precise)'}, {duration:g} s per endpoint, {concurrency} connections")
    print("servers: " + ", ".join(f"{f}: {FRAMEWORKS[f][2]}" for f in frameworks) + "\n")
    print("| Framework | Endpoint | Native req/s | baseroute req/s | Overhead | p50 ms (native / baseroute) | p99 ms (native / baseroute) |")
    print("| --- | --- | --: | --: | --: | --: | --: |")
    print("\n".join(rows))


def main() -> None:
    if sys.argv[1:2] == ["serve"]:
        framework, variant, port = sys.argv[2:5]
        factory, serve, _ = FRAMEWORKS[framework]
        serve(factory(variant == "native"), int(port))
        return
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--frameworks", nargs="+", choices=FRAMEWORKS, default=list(FRAMEWORKS))
    parser.add_argument("--duration", type=float, default=5, help="seconds of load per endpoint (default: 5)")
    parser.add_argument("--concurrency", type=int, default=64, help="open connections (default: 64)")
    args = parser.parse_args()
    bench(args.frameworks, args.duration, args.concurrency)


if __name__ == "__main__":
    main()
