# Reference

Everything listed here is importable from the top-level `baseroute` package. The pages describe each type and function, and the [framework support](reference/frameworks.md) page lists where frameworks differ.

## Routes and handlers

- [Router](reference/router.md): `Router` and its methods, URLs for routes, route options, mounted ASGI apps, path templates, and `PathPattern`.
- [Handlers](reference/handlers.md): where handler parameters come from, parameter markers, and return values.
- [Request](reference/requests.md): `Request`, form parsing and limits, and the data structures `URL`, `Address`, `QueryParams`, `Headers`, `FormData`, and `UploadFile`.
- [Responses](reference/responses.md): response classes, background tasks, JSON encoding, file responses, cookies, and `ServerSentEvent`.
- [WebSocket](reference/websockets.md): `WebSocket` members and when connections are accepted and closed.

## Middleware and security

- [Middleware](reference/middleware.md): `Middleware`, middleware order, `MaxBodySize`, and `CORS`.
- [Authentication](reference/authentication.md): `APIKey`, `BasicAuth`, `OAuthBearer`, `Sessions`, session stores, `OAuthLogin`, `requires_scopes`, and `Identity`.
- [Exceptions](reference/errors.md): `HTTPException` and its subclasses, websocket exceptions, exception handlers, and status enums.

## Documents and frameworks

- [OpenAPI](reference/openapi.md): `OpenAPI` and what the generated document contains.
- [MCP](reference/mcp.md): `Router.mcp`, `current_request`, and how the MCP server runs on each framework.
- [Framework support](reference/frameworks.md): every supported framework, what `apply` accepts, the extra to install, features and limits per framework, and the plain ASGI and WSGI apps.
- [Benchmark results](reference/benchmarks.md): the time baseroute adds in process, and native against baseroute handlers over HTTP on every framework, measured on one machine.

```{toctree}
---
hidden: true
maxdepth: 1
---
reference/router
reference/handlers
reference/requests
reference/responses
reference/websockets
reference/middleware
reference/authentication
reference/errors
reference/openapi
reference/mcp
reference/frameworks
reference/benchmarks
```
