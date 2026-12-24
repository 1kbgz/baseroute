# Tutorial: serve one router from FastAPI and Flask

In this tutorial we will write a small greeting API once, serve it with FastAPI, look at its interactive API docs, and then serve the same code with Flask without changing it.

## Install

Create a virtual environment, then install baseroute with FastAPI, Flask, and pydantic support, plus uvicorn to run the FastAPI app:

```bash
pip install "baseroute[fastapi,flask,pydantic]" uvicorn
```

## Write the router

Create a file named `greetings.py`:

```python
from pydantic import BaseModel

from baseroute import Router

router = Router(prefix="/api")


class Greeting(BaseModel):
    name: str
    times: int = 1


@router.middleware
async def add_server_header(request, call_next):
    response = await call_next(request)
    response.headers["x-greeter"] = "baseroute"
    return response


@router.get("/hello/{name}", tags=["greetings"])
def hello(name: str, excited: bool = False):
    """Greet one person."""
    return {"message": f"Hello, {name}" + ("!" if excited else ".")}


@router.post("/greetings", tags=["greetings"])
def greet_many(greeting: Greeting):
    """Greet one person several times."""
    return {"messages": [f"Hello, {greeting.name}."] * greeting.times}
```

Nothing in this file mentions a web framework. `router` only records the two routes and the middleware.

## Serve it with FastAPI

Create `fastapi_app.py` next to it:

```python
from fastapi import FastAPI

from greetings import router

app = router.apply(FastAPI())
```

Start the server:

```bash
uvicorn fastapi_app:app --port 8000
```

In a second terminal, call the first route:

```bash
curl -i "http://127.0.0.1:8000/api/hello/Ada?excited=true"
```

The output should end like this:

```
x-greeter: baseroute

{"message":"Hello, Ada!"}
```

Notice the `x-greeter` header: the middleware ran around the handler. Now send a greeting to the second route:

```bash
curl -X POST http://127.0.0.1:8000/api/greetings -H "content-type: application/json" -d '{"name": "Ada", "times": 2}'
```

```
{"messages":["Hello, Ada.","Hello, Ada."]}
```

The body was checked against `Greeting` before `greet_many` ran. Send a value that is not a number and see what happens:

```bash
curl -X POST http://127.0.0.1:8000/api/greetings -H "content-type: application/json" -d '{"name": "Ada", "times": "lots"}'
```

```
{"detail":[{"type":"int_parsing","loc":["body","times"],"msg":"Input should be a valid integer, unable to parse string as an integer","input":"lots"}]}
```

The response has status 422, and `loc` points at the field that failed.

## Open the API docs

With uvicorn still running, open <http://127.0.0.1:8000/docs> in a browser. FastAPI's docs page lists both routes under a **greetings** heading, with the docstrings as descriptions. Expand **POST /api/greetings** and you will see the `Greeting` schema with its `name` and `times` fields. Click **Try it out**, then **Execute**, and the page sends the example body to your server.

Stop uvicorn with Ctrl+C.

## Serve the same router with Flask

Create `flask_app.py`:

```python
from flask import Flask

from baseroute import OpenAPI
from greetings import router

app = router.apply(Flask(__name__), openapi=OpenAPI(title="Greetings"))
```

Flask has no API docs of its own, so `openapi=OpenAPI(...)` asks baseroute to serve them.

Start Flask's development server:

```bash
flask --app flask_app run --port 8001
```

Repeat the first request against the new port:

```bash
curl -i "http://127.0.0.1:8001/api/hello/Ada?excited=true"
```

You should see the same `x-greeter: baseroute` header and the same body, `{"message":"Hello, Ada!"}`. Try `/api/hello/Ada` without the query string and the message ends with a period instead.

Open <http://127.0.0.1:8001/docs>. The same two routes appear, this time on a page served by baseroute.

## What we built

We now have one `greetings.py` that runs unchanged on two frameworks. The handlers read path and query parameters by name and a validated body by type, the middleware wraps every route, and each app received the routes, and their API docs, through `router.apply`.

From here, the [how-to guides](how-to.md) cover headers, forms, uploads, streaming, authentication, websockets, API docs, and [the other frameworks](how-to/frameworks.md). [About baseroute](explanation.md) describes what `apply` does with your routes.
