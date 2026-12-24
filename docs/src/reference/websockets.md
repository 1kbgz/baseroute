# WebSocket

| Member                                                                                                            | Description                                                   |
| ----------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------- |
| `url`, `path`, `root_path`, `query`, `path_params`, `headers`, `cookies`, `client`, `state`, `identity`, `native` | As on `Request`.                                              |
| `accept()`                                                                                                        | Accept the connection. Does nothing once accepted.            |
| `receive()`                                                                                                       | Next message as `str` (text frame) or `bytes` (binary frame). |
| `receive_text()`, `receive_bytes()`, `receive_json()`                                                             | Next message converted.                                       |
| `send(data)`                                                                                                      | Send `str` as a text frame or `bytes` as a binary frame.      |
| `send_text(data)`, `send_bytes(data)`, `send_json(data)`                                                          | Send a typed frame. `send_json` sends text.                   |
| `close(code=1000, reason="")`                                                                                     | Close the connection. Further calls do nothing.               |
| `accepted`                                                                                                        | `True` after `accept`.                                        |
| `closed`                                                                                                          | `True` after `close`, or once the client is gone.             |
| `async for message in ws`                                                                                         | Iterate over incoming messages until the client disconnects.  |

The connection is accepted before the handler is called and closed with 1000 after it returns. On a route registered with `accept=False`, middleware and the handler run before the connection is accepted, and the handler accepts it with `accept()` or through `native` (for example a Starlette `WebSocket`'s `accept()`); raising `WebSocketException` before then refuses the handshake. baseroute does not close a connection again that the handler already closed through `native`, or whose client disconnect it already received there. Receives and sends after the client has disconnected, and sends once `closed` is `True`, raise `WebSocketDisconnect`, never the framework's or server's own exception. If the handler raises `WebSocketException`, the connection is closed with its code and reason. A missing required query parameter closes the connection with 1008 before it is accepted.

`Request` and `WebSocket` both subclass `Connection`, which holds the members they share: `url`, `path`, `root_path`, `query`, `path_params`, `headers`, `cookies`, `client`, `state`, `identity`, and `native`.
