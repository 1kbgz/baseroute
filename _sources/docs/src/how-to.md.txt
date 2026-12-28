# How-to guides

These guides assume you have a `Router` and know how to apply it to an app (the [tutorial](tutorial.md) covers that). Each guide solves one task. The examples start from:

```python
from baseroute import Router

router = Router()
```

For every class and parameter mentioned in the guides, see the [reference](reference.md).

## Handling requests

- [Reading requests](how-to/requests.md): path, query, header, and cookie parameters, validated JSON bodies, forms and uploads, size limits, and streamed bodies.
- [Sending responses](how-to/responses.md): status codes, headers, cookies, redirects, links to other routes, files, streams, server-sent events, background work, and response models.
- [Handling errors](how-to/errors.md): error responses, handlers for your own exceptions, and login redirects on 401.
- [Websockets](how-to/websockets.md): handling, refusing, and closing websocket connections, and passing them to framework code.

## Securing routes

- [Authentication](how-to/authentication.md): API keys, user names and passwords, OAuth 2.0 access tokens, scopes, and your own authentication middleware.
- [Sessions and browser login](how-to/sessions.md): cookie and server-side sessions, and login through OpenID Connect or OAuth providers.
- [Middleware](how-to/middleware.md): middleware on one route, CORS, websocket checks, and changing every response.

## Building and running the app

- [Organizing routes](how-to/routing.md): prefixes, one router in several apps, and mounting other ASGI apps behind your middleware.
- [Running on each framework](how-to/frameworks.md): a complete example for every supported framework, running without a framework, Robyn's JSON encoding, and serving under a proxy path.
- [MCP tools](how-to/mcp.md): let AI assistants call your functions, with authentication, OAuth login, and public hosts.
- [OpenAPI and docs pages](how-to/openapi.md): Swagger UI and ReDoc pages, and describing routes and authentication in the OpenAPI document.

```{toctree}
---
hidden: true
maxdepth: 1
---
how-to/requests
how-to/responses
how-to/errors
how-to/websockets
how-to/authentication
how-to/sessions
how-to/middleware
how-to/routing
how-to/frameworks
how-to/mcp
how-to/openapi
```
