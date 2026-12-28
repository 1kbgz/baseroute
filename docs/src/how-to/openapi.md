# OpenAPI and docs pages

These guides show how to publish an OpenAPI document for your routes, serve Swagger UI and ReDoc pages, and control what each route shows there. [OpenAPI](../reference/openapi.md) lists every option and what the document contains.

## How to serve interactive API docs

On FastAPI, Robyn, and Litestar there is nothing to do: `apply` adds the routes to the framework's own document, so they appear next to the app's native routes. A component schema whose name the app already uses for a different definition is added under a numbered name, such as `Pet2`, so neither side's operations point at the wrong schema. FastAPI and Robyn serve it at `/docs` and `/openapi.json`, Litestar at `/schema` (Swagger UI at `/schema/swagger`, the document at `/schema/openapi.json`).

On every other framework, pass an `OpenAPI` to `apply`:

```python
from baseroute import OpenAPI

app = router.apply(Flask(__name__), openapi=OpenAPI(title="Inventory", version="1.2.0"))
```

This serves the document at `/openapi.json`, Swagger UI at `/docs`, and ReDoc at `/redoc`. Pass `docs_url=None` or `redoc_url=None` to leave a page out, or different paths to move them. The pages load their scripts from the jsDelivr CDN.

To write the document to a file instead, for example to generate a client, call `OpenAPI(...).schema(router)` and dump the result as JSON.

## How to describe a route in the API docs

Pass route options to the decorator. A docstring becomes the description:

```python
@router.delete(
    "/items/{item_id:int}",
    summary="Delete an item",
    tags=["items"],
    status=204,
    responses={404: {"description": "No such item"}},
)
def delete_item(item_id: int):
    """Delete the item permanently. This cannot be undone."""
```

Add `deprecated=True` to mark a route as deprecated, `include_in_schema=False` to leave it out, and `operation_id` to fix the name that generated clients use. `name` replaces the function name in the default summary and operation ID.

For anything the options do not cover, pass `openapi_extra`. It is merged into the generated operation, so nested mappings such as `responses` keep their generated keys:

```python
@router.get("/items", openapi_extra={"x-internal": True, "responses": {"200": {"description": "Every item"}}})
def list_items() -> list[Item]: ...
```

In the `responses` option, a value can also be a model, or a mapping with a `model` key, to document the error body.

To describe a parameter, pass `description`, `examples`, or `deprecated` to its `Query`, `Header`, `Cookie`, `Path`, or `Body` marker.

## How to show authentication in the API docs

`APIKey`, `BasicAuth`, and `OAuthBearer` add themselves to the API docs. For your own authentication middleware, override `openapi_security`. Return the security schemes and the requirements that satisfy the middleware:

```python
from baseroute import Middleware, Unauthorized


class KeyAuth(Middleware):
    async def http(self, request, call_next):
        if request.headers.get("x-api-key") != "secret":
            raise Unauthorized()
        return await call_next(request)

    def openapi_security(self):
        return {"apiKey": {"type": "apiKey", "in": "header", "name": "x-api-key"}}, [{"apiKey": []}]
```

Every route behind this middleware is listed with that requirement, and the docs page shows an **Authorize** button. Several requirements in the list are alternatives; when several middleware add requirements, a request must satisfy all of them.
