# Websockets

These guides show how to handle websocket connections, refuse or close them with a code, and hand them to code written for one framework. [WebSocket](../reference/websockets.md) lists every member and when connections are accepted and closed.

## How to handle a websocket

```python
from baseroute import WebSocket


@router.websocket("/ws/chat/{room}")
async def chat(ws: WebSocket, room: str, user: str = "anonymous"):
    await ws.send_json({"joined": room, "user": user})
    async for message in ws:
        await ws.send(f"{user}: {message}")
```

The loop ends when the client disconnects. On Quart the handler is cancelled instead, so put cleanup in a `finally` block. Path and query parameters work as they do for HTTP handlers. Robyn does not support path parameters on websocket routes.

## How to reject or close a websocket with a code

Raise `WebSocketException`, or call `close` with a code from `WebSocketClose`:

```python
from baseroute import WebSocketClose, WebSocketException


@router.websocket("/ws/private")
async def private(ws: WebSocket, token: str = ""):
    if token != "secret":
        raise WebSocketException(WebSocketClose.POLICY_VIOLATION, "bad token")
    await ws.send_text("welcome")
    await ws.close(WebSocketClose.GOING_AWAY, "server restarting")
```

Robyn closes the connection without sending a code or reason.

## How to accept a websocket in the handler

Register the route with `accept=False` when the handler should decide whether to accept, or when it hands the connection to code that accepts it itself. Middleware still runs first:

```python
from baseroute import WebSocket, WebSocketClose, WebSocketException


@router.websocket("/ws/feed", accept=False)
async def feed(ws: WebSocket):
    if too_many_clients():
        raise WebSocketException(WebSocketClose.TRY_AGAIN_LATER, "busy")
    await ws.accept()
    await ws.send_text("subscribed")
```

To pass the connection to a library written for one framework, give it `ws.native`. On FastAPI and Starlette that is Starlette's `WebSocket`, not yet accepted:

```python
from starlette.websockets import WebSocket as StarletteWebSocket


async def serve_updates(websocket: StarletteWebSocket):
    # written for Starlette: accepts the connection and talks to it directly
    await websocket.accept()
    await websocket.send_json({"status": "ready"})


@router.websocket("/updates", accept=False)
async def updates(ws: WebSocket):
    await serve_updates(ws.native)
```

baseroute closes the connection when the handler returns, unless the library already closed it or saw the client leave. Tornado and Robyn accept every websocket before the handler runs, so there `accept=False` only changes when your code runs.
