# Handlers

A handler is a sync or async function. On Flask and `falcon.App`, which are WSGI, a sync handler runs on the server's request thread. On every other framework it runs in a worker thread (`asyncio.to_thread`), so it does not block the event loop.

On Flask and `falcon.App`, each request runs on an idle event loop from a pool shared by the server's threads, in a fresh copy of the request thread's context. Tasks a request leaves running are cancelled once its response is complete, and the loop goes back to the pool.

Each parameter is filled from the first source that applies:

| Parameter                                                                      | Value                                                                     |
| ------------------------------------------------------------------------------ | ------------------------------------------------------------------------- |
| annotated `Request`, or named `request`                                        | the request                                                               |
| annotated `Annotated[T, marker]` with a [parameter marker](#parameter-markers) | the value from the marker's location, validated as `T`                    |
| name matches a path parameter                                                  | the converted path value                                                  |
| annotated `Identity`                                                           | `request.identity`; 401 if it is `None` and the parameter has no default  |
| annotated `BackgroundTasks`                                                    | a new [`BackgroundTasks`](responses.md#background-tasks) for this request |
| annotated `bytes`                                                              | `await request.body()`                                                    |
| annotated `FormData`                                                           | `await request.form()`, with the limits of the handler's `Form` marker    |
| annotated `UploadFile`                                                         | the file in the form field of the same name                               |
| annotated with a [model type](router.md#route-options)                         | the JSON body, validated as that type                                     |
| any other                                                                      | the query parameter of the same name, validated as its annotation         |

`X | None` is treated as `X` when choosing the source. A parameter without a value uses its default.

Other `Annotated` metadata, such as pydantic's `Field(...)`, `StringConstraints`, `AfterValidator`, `BeforeValidator`, and `WrapValidator`, is kept when the value is validated, with or without a parameter marker in the same `Annotated`. Validation uses `Annotated[T, *metadata]`, and the OpenAPI schema includes what the metadata adds, such as a `description` or `exclusiveMinimum`.

Validation uses msgspec for types involving a `Struct` and pydantic for everything else. A JSON body is validated from its raw bytes, so pydantic applies its JSON-mode rules, as `model_validate_json` does: a strict model accepts an ISO 8601 string for a `datetime` field, for example. Without pydantic, `str`, `int`, `float`, `bool`, enums, `dict`, `list`, and unannotated parameters still work, and `bool` accepts `1/0`, `true/false`, `yes/no`, `on/off`; other annotations, including `X | None`, raise `TypeError` from `compile` and `apply`. A path value already converted to the annotated type is not validated again, unless the annotation has other metadata.

When parameters are missing or invalid, every error is collected and the response is `RequestValidationError`: status 422 with body `{"detail": [error, ...]}`. Each error has `type`, `loc`, `msg`, and `input`. `loc` starts with `"query"`, `"header"`, `"cookie"`, `"path"`, or `"file"` followed by the wire name, or with `"body"` followed by the path to the failing field.

Websocket handlers must be async. Their parameters are filled the same way, except that the connection is a parameter annotated `WebSocket` or named `websocket` or `ws`, and body sources do not apply. Validation errors close the connection with 1008 and a reason listing the errors, cut to the 123 bytes a close frame allows.

## Parameter markers

Used as `Annotated[T, Marker(...)]`. Every marker takes `alias`, `description`, `examples`, and `deprecated`; the last three only affect the OpenAPI document.

| Marker                                | Source                                                                               | Name on the wire                                                                     |
| ------------------------------------- | ------------------------------------------------------------------------------------ | ------------------------------------------------------------------------------------ |
| `Query()`                             | query string. `list[T]` (and `tuple`, `set`) collects every value of a repeated key. | `alias`, else the parameter name                                                     |
| `Header(convert_underscores=True)`    | request headers. `list[T]` collects every value.                                     | `alias`, else the parameter name with `_` replaced by `-` when `convert_underscores` |
| `Cookie()`                            | request cookies                                                                      | `alias`, else the parameter name                                                     |
| `Path()`                              | path parameters                                                                      | `alias`, else the parameter name                                                     |
| `Body(media_type="application/json")` | the JSON body, for types that are not model types, such as `int`                     | not used                                                                             |
| `Form(**limits)`                      | the form, for a `FormData` parameter                                                 | not used                                                                             |
| `File(**limits)`                      | the file in a form field, for an `UploadFile` parameter                              | `alias`, else the parameter name                                                     |

`Form` and `File` take the limits of `request.form()` as keyword arguments with the same defaults: `max_files=1000`, `max_fields=1000`, `max_part_size=1048576`. A handler's form is parsed once, so every `FormData` and `UploadFile` parameter of the handler uses the limits of its `Form` and `File` markers, and those markers must all give the same limits. `compile` and `apply` raise `TypeError` when they differ, and when a `Form` marker is on a parameter that is not `FormData` or a `File` marker on one that is not `UploadFile`.

## Return values

| Returned value                      | Response                                      |
| ----------------------------------- | --------------------------------------------- |
| `Response` or a subclass            | sent as is                                    |
| `None`                              | 204 with an empty body                        |
| `dict`, `list`, or other JSON value | `JSONResponse`                                |
| `str`                               | `PlainTextResponse`                           |
| `bytes`, `bytearray`, `memoryview`  | `Response` with `application/octet-stream`    |
| `(body, status)`                    | `body` converted as above, with `status`      |
| `(body, status, headers)`           | as above, with each header in the mapping set |

When the route has a response model (see `response_model` in [route options](router.md#route-options)), any returned value other than a `Response` is validated against it and serialized as JSON from the validated value, which drops fields not in the model. Pydantic types are serialized with `by_alias=True`, as FastAPI does, so a field with an alias is written under its alias. Pydantic models, dataclasses, and msgspec `Struct`s returned without a response model are serialized as JSON too. A return value that fails response validation raises `baseroute.models.ValidationFailure`, which the framework reports as an unhandled error.
