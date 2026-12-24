# Request

`Request(method, url, *, path_params=None, headers=(), client=None, body=b"", stream=None, form=None, root_path="", native=None)`

Backends construct requests; handlers receive them.

| Member          | Type                      | Description                                                                                                                  |
| --------------- | ------------------------- | ---------------------------------------------------------------------------------------------------------------------------- |
| `method`        | `str`                     | Upper-case method.                                                                                                           |
| `url`           | `URL`                     | Full URL as received, including `root_path` (see [Root path](frameworks.md#root-path)).                                      |
| `path`          | `str`                     | `url.path`.                                                                                                                  |
| `root_path`     | `str`                     | The path the app is served under, without a trailing `/`; `""` when there is none. See [Root path](frameworks.md#root-path). |
| `query`         | `QueryParams`             | Parsed from `url.query` on first access.                                                                                     |
| `path_params`   | `dict[str, Any]`          | Converted path parameters.                                                                                                   |
| `headers`       | `Headers`                 | Request headers.                                                                                                             |
| `cookies`       | `dict[str, str]`          | Parsed from every `Cookie` header on first access.                                                                           |
| `client`        | `Address \| None`         | Peer address, when the framework reports it.                                                                                 |
| `state`         | `dict[str, Any]`          | Per-request storage for middleware and handlers.                                                                             |
| `identity`      | `Identity \| None`        | Set by authentication middleware; `None` by default.                                                                         |
| `session`       | `dict[str, Any]`          | Session data from `Sessions` middleware. Raises `RuntimeError` without it.                                                   |
| `native`        | `Any`                     | The framework's own request object.                                                                                          |
| `max_body_size` | `int \| None`             | The body size limit set by [`MaxBodySize`](middleware.md#maxbodysize); `None` for no limit.                                  |
| `stream()`      | async iterator of `bytes` | Body chunks. Raises `RuntimeError` if the body was already streamed.                                                         |
| `body()`        | coroutine → `bytes`       | The whole body, cached after the first read.                                                                                 |
| `text()`        | coroutine → `str`         | The body decoded as UTF-8.                                                                                                   |
| `json()`        | coroutine → `Any`         | The body decoded as JSON; an empty body gives `None`.                                                                        |
| `form()`        | coroutine → `FormData`    | The parsed form, cached. Raises `UnsupportedMediaType` for other content types and `BadRequest` (see below).                 |

`form()` parses a multipart body as it streams in and writes each file to its `UploadFile` as it arrives. Text before the first boundary and after the last one is ignored, and a body that ends before its closing boundary keeps the parts completed before the end. Besides syntax errors, `form()` raises `BadRequest` when the boundary is longer than 256 bytes, a part has more than 8 headers or a header line longer than 4224 bytes, or a field name, filename, or field value is not UTF-8.

`form(*, max_files=1000, max_fields=1000, max_part_size=1048576)` stops reading the body and raises `BadRequest` (400) as soon as the form crosses one of its limits. The detail is plain text, worded as Starlette words it:

| Limit           | Applies to                                                                                                  | Detail                                                                                                                                           |
| --------------- | ----------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------ |
| `max_files`     | multipart parts with a filename                                                                             | `Too many files. Maximum number of files is {max_files}.`                                                                                        |
| `max_fields`    | multipart parts without a filename; non-empty `&`-separated fields of an urlencoded body                    | `Too many fields. Maximum number of fields is {max_fields}.`                                                                                     |
| `max_part_size` | the value of a multipart part without a filename; the encoded `name=value` of an urlencoded field, in bytes | `Part exceeded maximum size of {max_part_size // 1024}KB.` (multipart), `Field exceeded maximum size of {max_part_size // 1024}KB.` (urlencoded) |

A form with exactly the maximum number of files or fields, or a field of exactly `max_part_size` bytes, is accepted. File contents have no size limit: they are written to each `UploadFile`, which keeps up to 1 MiB in memory and the rest in a temporary file. A form already parsed is returned whatever limits a later call passes.

## Data structures

| Class                                                                            | Description                                                                                                                                                                                                     |
| -------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `URL(str)`                                                                       | A `str` with `scheme`, `netloc`, `hostname`, `port`, `path`, `query`, and `fragment` properties.                                                                                                                |
| `Address(host, port=None)`                                                       | Named tuple for a peer address.                                                                                                                                                                                 |
| `QueryParams(items)`                                                             | Read-only ordered multi-value mapping. `items` is a query string, a mapping, or `(key, value)` pairs. `q[key]` returns the first value; `getall(key)` returns all; `multi_items()` returns every pair.          |
| `Headers(items)`                                                                 | Like `QueryParams` with case-insensitive keys. `h[key] = value` replaces every value for the key; `add(key, value)` appends; `del h[key]` removes all.                                                          |
| `FormData(items)`                                                                | Like `QueryParams`, with `str` values for fields and `UploadFile` values for files. `await close()` closes every file.                                                                                          |
| `UploadFile(filename, *, content_type="application/octet-stream", headers=None)` | An uploaded file spooled to disk above 1 MiB. Attributes: `filename`, `content_type`, `headers`, `size`, `file` (binary file object). Async methods: `read(size=-1)`, `write(data)`, `seek(offset)`, `close()`. |
