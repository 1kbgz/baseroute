# Tutorial: serve one router from FastAPI and Flask

In this tutorial we will write a small greeting API once, serve it with FastAPI, and then serve the same code with Flask without changing it.

## Install

Create a virtual environment, then install baseroute with FastAPI and Flask support, plus uvicorn to run the FastAPI app:

```bash
pip install "baseroute[fastapi,flask]" uvicorn
```

## Write the router

Create a file named `greetings.py`:

```python
from baseroute import Request, Router

router = Router(prefix="/api")


@router.middleware
async def add_server_header(request, call_next):
    response = await call_next(request)
    response.headers["x-greeter"] = "baseroute"
    return response


@router.get("/hello/{name}")
def hello(name: str, excited: bool = False):
    return {"message": f"Hello, {name}" + ("!" if excited else ".")}


@router.post("/echo")
async def echo(request: Request):
    return {"you sent": await request.json()}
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

Notice the `x-greeter` header: the middleware ran around the handler. Now send some JSON to the second route:

```bash
curl -X POST http://127.0.0.1:8000/api/echo -H "content-type: application/json" -d '{"n": 1}'
```

```
{"you sent":{"n":1}}
```

Stop uvicorn with Ctrl+C.

## Serve the same router with Flask

Create `flask_app.py`:

```python
from flask import Flask

from greetings import router

app = router.apply(Flask(__name__))
```

Start Flask's development server:

```bash
flask --app flask_app run --port 8001
```

Repeat the first request against the new port:

```bash
curl -i "http://127.0.0.1:8001/api/hello/Ada?excited=true"
```

You should see the same `x-greeter: baseroute` header and the same body, `{"message":"Hello, Ada!"}`. Try `/api/hello/Ada` without the query string and the message ends with a period instead.

## What we built

We now have one `greetings.py` that runs unchanged on two frameworks. The handlers read path and query parameters by name, the middleware wraps every route, and each app received the routes through `router.apply`.

From here, the [how-to guides](how-to.md) cover forms, uploads, streaming, websockets, and the other frameworks. [About baseroute](explanation.md) describes what `apply` does with your routes.
