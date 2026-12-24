# Reading requests

These guides show how to read what a client sent: path and query parameters, headers, cookies, JSON and form bodies, uploads, and large bodies. [Handlers](../reference/handlers.md) lists where each handler parameter comes from, and [Request](../reference/requests.md) lists every member of a request.

## How to read path and query parameters

Name a handler parameter after the path parameter or query parameter you want. Annotate it with the type you want, and give a default to make a query parameter optional:

```python
@router.get("/users/{user_id:int}/posts")
def list_posts(user_id: int, page: int = 1, drafts: bool = False, tag: str | None = None):
    return {"user": user_id, "page": page, "drafts": drafts, "tag": tag}
```

A path value that does not match its converter returns 404. A missing required query parameter, or one that fails validation, returns 422 with the errors in the body. With pydantic installed, any type pydantic validates works, including enums, `datetime`, and `Literal`. Without it, `str`, `int`, `float`, `bool`, and enums still work, but `X | None` types such as `str | None`, and generic types such as `list[str]`, need pydantic.

To read a repeated key such as `?tag=a&tag=b`, or a query parameter whose name is not a valid Python identifier, use `Query`:

```python
from typing import Annotated

from baseroute import Query


@router.get("/search")
def search(tags: Annotated[list[str], Query(alias="tag")] = [], sort_by: Annotated[str, Query(alias="sort-by")] = "date"):
    return {"tags": tags, "sort": sort_by}
```

## How to read headers and cookies as parameters

Annotate the parameter with `Header()` or `Cookie()`:

```python
from typing import Annotated

from baseroute import Cookie, Header


@router.get("/session")
def session(user_agent: Annotated[str, Header()], session_id: Annotated[str | None, Cookie(alias="session")] = None):
    return {"agent": user_agent, "session": session_id}
```

`Header()` turns underscores into hyphens, so `user_agent` reads the `user-agent` header. Pass `alias` to name the header or cookie directly. Validation works as it does for query parameters.

## How to validate a JSON body

Annotate a parameter with a pydantic model, a dataclass, a `TypedDict`, or a msgspec `Struct`. The body is decoded and validated before the handler runs:

```python
from pydantic import BaseModel, Field


class NewItem(BaseModel):
    name: str
    price: float = Field(gt=0)
    tags: list[str] = []


@router.post("/items")
def create_item(item: NewItem):
    return {"name": item.name, "price": item.price}, 201
```

Invalid JSON, or a body that fails validation, returns 422 with each error's location, such as `["body", "price"]`. Pydantic validates models, dataclasses, and `TypedDict`s; install `baseroute[pydantic]`. msgspec validates `Struct`s; install `baseroute[msgspec]`.

To run your own checks, add pydantic validators with `Annotated`. They run for the body, and for query, header, cookie, and path parameters, also next to a marker such as `Body()` or `Query()`:

```python
from typing import Annotated

from pydantic import AfterValidator, Field


def no_test_items(item: NewItem) -> NewItem:
    if item.name.startswith("test"):
        raise ValueError("test items are not accepted")
    return item


@router.post("/items/checked")
def create_checked_item(item: Annotated[NewItem, AfterValidator(no_test_items)], limit: Annotated[int, Field(gt=0)] = 10):
    return {"name": item.name}
```

A `ValueError` raised by a validator becomes a 422 error at the parameter's location.

For an unvalidated body, annotate the parameter as `dict` or `list`. To read a single value such as a bare number as the body, use `Annotated[int, Body()]`. In an async handler you can also call `await request.json()`, `await request.body()`, or `await request.text()`.

## How to accept form posts and file uploads

Annotate a parameter as `FormData` to receive every field, or as `UploadFile` to receive the file sent under that field name:

```python
from baseroute import FormData, UploadFile


@router.post("/reports")
async def upload_report(form: FormData, report: UploadFile):
    data = await report.read()
    return {"title": form["title"], "filename": report.filename, "bytes": len(data)}
```

This works for both `application/x-www-form-urlencoded` and `multipart/form-data` bodies. If the `report` field is missing or is not a file, the request gets a 422 response. Give the parameter a default of `None` to make it optional. Other content types return 415.

## How to limit the size of forms

By default a form may have 1000 files, 1000 other fields, and fields of up to 1 MiB each. A request over a limit gets a 400 response, and parsing stops at the limit without reading the rest of the body. To change the limits on a route, add a `Form` marker to its `FormData` parameter, or a `File` marker to an `UploadFile` parameter:

```python
from typing import Annotated

from baseroute import File, Form, FormData, UploadFile


@router.post("/contact")
async def contact(form: Annotated[FormData, Form(max_files=0, max_fields=10, max_part_size=16 * 1024)]):
    return {"subject": form["subject"]}


@router.post("/avatar")
async def avatar(image: Annotated[UploadFile, File(max_files=1, max_fields=0)]):
    return {"bytes": image.size}
```

To use the same limits on every route of a router, define the annotation once and use it in each handler:

```python
SmallForm = Annotated[FormData, Form(max_fields=20, max_part_size=64 * 1024)]


@router.post("/feedback")
async def feedback(form: SmallForm): ...
```

In a handler or middleware that reads the form itself, pass the limits to `request.form()`:

```python
form = await request.form(max_fields=20, max_part_size=64 * 1024)
```

The first read parses the form, so its limits are the ones that apply. If middleware calls `request.form()` before the handler runs, the handler's markers have no effect.

The limits do not cap the size of uploaded files, which are written to temporary files as they arrive. To cap the size of a whole request, see [How to limit the size of request bodies](#how-to-limit-the-size-of-request-bodies). On Robyn, the limits are checked after Robyn has read and parsed the whole multipart body.

## How to limit the size of request bodies

Add `MaxBodySize` with the most bytes a body may have. A larger body gets a 413 response:

```python
from baseroute import MaxBodySize

api = Router(prefix="/api", middleware=[MaxBodySize(1024 * 1024)])

uploads = Router(prefix="/uploads", middleware=[MaxBodySize(100 * 1024 * 1024)])
api.include(uploads)
```

Here every route under `/api` accepts bodies up to 1 MiB, and routes under `/api/uploads` up to 100 MiB, since the innermost `MaxBodySize` applies. A body with a `Content-Length` over the limit is refused before it is read, and one without is refused as soon as it goes over.

Quart, Litestar, and Tornado also have limits of their own, of 16 MiB, 10 MB, and 100 MB by default, which apply first. To accept larger bodies there, raise them too: Quart's `MAX_CONTENT_LENGTH` setting, Litestar's `request_max_body_size`, or Tornado's `max_body_size` when starting the server. Tornado and Robyn read the whole body before baseroute sees it, so to protect their memory, use their limits or a proxy in front of the server, for example nginx's `client_max_body_size`.

## How to process a large body without loading it into memory

Iterate over `request.stream()` in an async handler:

```python
from baseroute import Request


@router.post("/ingest")
async def ingest(request: Request):
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
    return {"bytes": total}
```

A body can be streamed once. Robyn reads the whole body before baseroute sees it, so on Robyn the stream yields one chunk.

Tornado rejects bodies larger than its `max_body_size`, 100 MB by default. To accept larger uploads, raise it when starting the server: `app.listen(port, max_body_size=1024**3)`.

## How to read cookies, headers, and the client address

```python
@router.get("/whoami")
def whoami(request: Request):
    return {
        "session": request.cookies.get("session"),
        "agent": request.headers.get("user-agent"),
        "client": request.client.host if request.client else None,
        "url": str(request.url),
    }
```

Header lookups ignore case. `request.client.port` is `None` on frameworks that do not report it. To receive a single header or cookie as a parameter, see [How to read headers and cookies as parameters](#how-to-read-headers-and-cookies-as-parameters).
