# Sending responses

These guides show how to control what a handler sends back: status, headers, cookies, redirects, files, streams, server-sent events, and work done after the response. [Responses](../reference/responses.md) lists every response class and how each framework sends it.

## How to set the status code and headers

Return a tuple of `(body, status)` or `(body, status, headers)`, or build a `Response` yourself:

```python
from baseroute import HTTPStatus, JSONResponse


@router.post("/jobs")
def start_job():
    return {"id": 7}, HTTPStatus.ACCEPTED, {"location": "/jobs/7"}


@router.get("/jobs/{job_id:int}")
def get_job(job_id: int):
    return JSONResponse({"id": job_id, "state": "running"}, headers={"cache-control": "no-store"})
```

Returning `None` sends 204 No Content.

## How to set and delete cookies

```python
from baseroute import Response


@router.post("/login")
def login():
    response = Response("signed in")
    response.set_cookie("session", "abc123", httponly=True, secure=True, max_age=3600)
    return response


@router.post("/logout")
def logout():
    response = Response("signed out")
    response.delete_cookie("session")
    return response
```

## How to redirect

```python
from baseroute import RedirectResponse


@router.get("/old-path")
def moved():
    return RedirectResponse("/new-path", status=301)
```

The default status is 307, which keeps the request method.

## How to link to another route

Give the route a `name`, or use its function's name, and build its path or full URL with the router:

```python
from baseroute import RedirectResponse, Request


@router.get("/users/{id:int}", name="user")
def user(id: int):
    return {"id": id}


@router.post("/users")
def create_user(request: Request):
    new_id = 7  # save the user and get their id
    return RedirectResponse(router.url_for(request, "user", id=new_id), status=303)


@router.get("/users")
def list_users():
    return [{"id": 7, "href": router.url_path_for("user", id=7)}]
```

Call these on the router you apply, so the path includes the prefixes of the routers it includes. `url_for` adds the scheme, host, and any proxy path prefix from the request.

## How to send a file

```python
from baseroute import FileResponse


@router.get("/exports/latest")
def latest_export():
    return FileResponse("/var/exports/latest.csv", filename="export.csv")
```

The response always carries the whole file; range and conditional requests are not answered. `filename` makes browsers download it under that name; leave it out to display the file inline. The content type is guessed from the file extension unless you pass `media_type`.

## How to stream a response

Return a `StreamingResponse` wrapping a generator or async generator of `str` or `bytes`:

```python
import asyncio

from baseroute import StreamingResponse


@router.get("/countdown")
def countdown():
    async def numbers():
        for n in range(5, 0, -1):
            yield f"{n}\n"
            await asyncio.sleep(1)

    return StreamingResponse(numbers(), media_type="text/plain")
```

## How to push server-sent events

Return an `EventSourceResponse`. Yield `ServerSentEvent` objects to set the event name, id, or retry interval, or yield plain values to send them as `data` (non-string values are sent as JSON):

```python
from baseroute import EventSourceResponse, ServerSentEvent


@router.get("/progress")
def progress():
    async def events():
        for percent in (25, 50, 75, 100):
            yield {"percent": percent}
            await asyncio.sleep(0.5)
        yield ServerSentEvent("done", event="complete")

    return EventSourceResponse(events())
```

## How to run work after the response is sent

Add a parameter annotated `BackgroundTasks` and queue functions on it. They run once the client has the response, so a slow step such as sending an email does not delay it:

```python
from baseroute import BackgroundTasks


def send_welcome(address: str) -> None:
    ...  # your own mailer


@router.post("/signups")
def sign_up(email: str, tasks: BackgroundTasks):
    tasks.add_task(send_welcome, email)
    return {"status": "pending"}
```

Queued functions can be sync or async, and run in the order they were added. If one raises, the error is logged to the `baseroute` logger and the next one still runs. To attach work to a response you build yourself, set its `background`:

```python
response = PlainTextResponse("accepted", status=202)
response.background = tasks
return response
```

On Quart and Robyn the tasks start alongside sending the response, since neither framework has a hook for after it; the [reference](../reference/responses.md#background-tasks) lists each framework.

## How to control what a handler returns

Annotate the return type with a model, or pass `response_model`. The returned value is validated against the model and serialized from it, so fields not in the model are left out:

```python
from pydantic import BaseModel


class Item(BaseModel):
    id: int
    name: str


@router.get("/items/{item_id:int}", response_model=Item)
def read_item(item_id: int):
    return {"id": item_id, "name": "widget", "cost_price": 3.5}
```

The response is `{"id": 1, "name": "widget"}`. A return value that fails validation raises an error, which the framework reports as a 500. Returning a `Response` skips the model.

To change the success status, pass `status`, for example `@router.post("/items", status=201)`. A status returned in a tuple still takes precedence.
