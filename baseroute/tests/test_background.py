import asyncio
import logging

import pytest

from baseroute import BackgroundTasks, HTTPException, OpenAPI, PlainTextResponse, Request, Router
from baseroute.backends._sync import AfterClose
from baseroute.background import BackgroundTasks as Tasks


def call(router: Router, method: str = "GET", path: str = "/t"):
    (route,) = router.compile()[0]
    return asyncio.run(route.dispatch(Request(method, path)))


def test_tasks_run_in_order_and_survive_failures(caplog):
    seen = []

    async def later(x):
        seen.append(x)

    def boom():
        raise ValueError("nope")

    tasks = BackgroundTasks()
    tasks.add_task(seen.append, 1)
    tasks.add_task(boom)
    tasks.add_task(later, x=2)
    tasks.add_task(lambda: later(3))
    with caplog.at_level(logging.ERROR, logger="baseroute"):
        asyncio.run(tasks())
    assert seen == [1, 2, 3]
    assert "background task" in caplog.text and "ValueError: nope" in caplog.text


@pytest.mark.parametrize("middleware", [False, True])
def test_handler_parameter_attaches_tasks(middleware):
    router = Router()
    if middleware:

        @router.middleware
        async def passthrough(request, call_next):
            return await call_next(request)

    seen = []

    @router.get("/t")
    def handler(tasks: BackgroundTasks):
        tasks.add_task(seen.append, "ran")
        return {"ok": True}

    response = call(router)
    # a plain dict still comes back as JSON, now as a Response that carries the tasks
    assert (response.status, response.body) == (200, b'{"ok":true}')
    assert seen == []
    asyncio.run(response.background())
    assert seen == ["ran"]


def test_tasks_and_a_response_background_both_run():
    seen = []
    router = Router()

    @router.get("/t")
    def handler(tasks: BackgroundTasks):
        tasks.add_task(seen.append, "parameter")
        response = PlainTextResponse("x")
        response.background = Tasks()
        response.background.add_task(seen.append, "response")
        return response

    response = call(router)
    asyncio.run(response.background())
    assert seen == ["parameter", "response"]


def test_no_tasks_or_an_error_leaves_no_background():
    router = Router()

    @router.get("/t")
    def handler(tasks: BackgroundTasks):
        return "nothing queued"

    assert call(router).background is None
    failing = Router()

    @failing.get("/t")
    def raises(tasks: BackgroundTasks):
        tasks.add_task(print, "never")
        raise HTTPException(409)

    response = call(failing)
    assert (response.status, response.background) == (409, None)


def test_returned_tasks_object_is_not_added_twice():
    seen = []
    router = Router()

    @router.get("/t")
    def handler(tasks: BackgroundTasks):
        tasks.add_task(seen.append, 1)
        response = PlainTextResponse("x")
        response.background = tasks
        return response

    response = call(router)
    asyncio.run(response.background())
    assert seen == [1]


def test_parameter_is_not_in_the_openapi_document():
    router = Router()

    @router.get("/t")
    def handler(q: int, tasks: BackgroundTasks):
        return {}

    params = OpenAPI().schema(router)["paths"]["/t"]["get"]["parameters"]
    assert [p["name"] for p in params] == ["q"]


def test_after_close_runs_once_the_body_is_closed():
    seen = []

    class Body(list):
        def close(self):
            seen.append("closed")

    async def background():
        seen.append("background")

    body = AfterClose(Body([b"a", b"b"]), background)
    assert list(body) == [b"a", b"b"] and seen == []
    body.close()
    assert seen == ["closed", "background"]
    AfterClose([b"no close method"], background).close()
    assert seen[-1] == "background"
