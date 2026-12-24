# OpenAPI

`OpenAPI(title="API", version="0.1.0", *, description=None, servers=(), tags=(), openapi_url="/openapi.json", docs_url="/docs", redoc_url="/redoc")`

Describes a router as an OpenAPI 3.1 document.

| Member                     | Description                                                                                                                                                            |
| -------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `schema(router_or_routes)` | The document as a `dict`. Accepts a `Router` or the routes from `router.compile()[0]`.                                                                                 |
| `router(routes)`           | A `Router` serving the document at `openapi_url`, Swagger UI at `docs_url`, and ReDoc at `redoc_url`. A URL set to `None` is not served; the pages need `openapi_url`. |

The served pages load the document from the request's `root_path` followed by `openapi_url`. When the request has a `root_path` and no entry in `servers` has it as its `url`, the served document lists `{"url": <root_path>}` first in `servers`, as FastAPI does. `schema()` returns the document without it.

When passed to `apply(app, openapi=...)`, the served routes are added to the app. FastAPI, Robyn, and Litestar apps instead get the routes added to their own OpenAPI document, served at their own URLs, and the `OpenAPI` argument is not used. A Robyn or Litestar app created with OpenAPI disabled is treated like the other frameworks. On Litestar the routes are added to the served document (`/schema/openapi.json` and the docs pages) but not to `app.openapi_schema`, so `litestar schema openapi` leaves them out.

The document contains:

- `info`, `servers`, and `tags` from the constructor.
- One operation per route and method, except routes with `include_in_schema=False` and the `OPTIONS` routes added for preflight middleware. Paths use `{name}` without converters; `path` parameters appear as plain strings.
- Parameters from path, query, header, and cookie sources, with schemas from their types and the details given to their markers. Parameters with defaults are optional, and defaults that serialize as JSON are included.
- A request body for the JSON body (`application/json`), forms and uploads (`multipart/form-data`), or `bytes` (`application/octet-stream`).
- A success response with the route's `status` (default 200) and, when the handler's return type or response model is known, its content: JSON for a response model, model types, and plain values, `text/plain` for a `str` return type, and `application/octet-stream` for a `bytes` return type. A 422 response is added when the route validates a query, header, cookie, or body value.
- Named model types (pydantic models, dataclasses, `TypedDict`s, `Struct`s, and enums) under `components.schemas`, referenced with `$ref`. Pydantic names them as FastAPI does: by class name, with the module path added when two types share a name (`shop__models__Item`), and with type arguments for generic models (`Page_Item_`).
- Request bodies and parameters described in pydantic's validation mode, and responses (including `responses` entries) in serialization mode, which lists computed fields and uses serialization aliases. A model whose two schemas differ appears twice, as `Name-Input` and `Name-Output`.
- `openapi_extra` of each route, merged into its operation.
- Security requirements and schemes from each middleware's `openapi_security`.

Mounted ASGI apps are not in the document.
