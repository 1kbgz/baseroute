"""Work out once, per handler, where each parameter comes from, then bind connections to keyword arguments."""

import inspect
import typing
from collections.abc import Callable
from dataclasses import dataclass
from functools import cached_property
from operator import attrgetter
from typing import Annotated, Any

from .background import BackgroundTasks
from .connection import Identity
from .datastructures import FormData, UploadFile
from .exceptions import RequestValidationError, Unauthorized
from .models import Adapter, ValidationFailure, adapter_for, is_model, parse_json
from .params import Body, File, Form, Param
from .requests import Request

__all__ = ("Parameter", "Signature")

MISSING = inspect.Parameter.empty
_PASSTHROUGH = (MISSING, Any, str)
_MULTI = (list, tuple, set, frozenset)
_BODIES = ("json", "body", "form", "file")
Reader = Callable[[Any], Any]
"""Reads one parameter's value from a connection, or MISSING. Body readers return an awaitable."""


@dataclass
class Parameter:
    name: str
    source: str
    """One of: connection, identity, path, query, header, cookie, json, body, form, file."""
    annotation: Any
    default: Any
    marker: Param | None
    adapter: Adapter | None

    @cached_property
    def wire(self) -> str:
        return self.marker.wire_name(self.name) if self.marker else self.name

    @cached_property
    def required(self) -> bool:
        return self.default is MISSING

    @cached_property
    def location(self) -> list[str]:
        """The start of `loc` in validation errors: ["body"] for the JSON body, else [source, wire name]."""
        return ["body"] if self.source == "json" else [self.source, self.wire]

    @cached_property
    def multi(self) -> bool:
        return typing.get_origin(self.annotation) in _MULTI


def _unwrap(annotation: Any) -> tuple[Any, Param | None, Any]:
    """The bare type, the first parameter marker, and the type to validate: the bare type with any other metadata, such as pydantic validators."""
    if typing.get_origin(annotation) is Annotated:
        base, *extra = typing.get_args(annotation)
        markers = [m for m in extra if isinstance(m, Param)]
        rest = [m for m in extra if not isinstance(m, Param)]
        return base, markers[0] if markers else None, Annotated[(base, *rest)] if rest else base
    return annotation, None, annotation


def _optional_base(annotation: Any) -> Any:
    args = [a for a in typing.get_args(annotation) if a is not type(None)]
    return args[0] if len(args) == 1 and type(None) in typing.get_args(annotation) else annotation


def _source(name: str, annotation: Any, marker: Param | None, path_names: set[str], connection: type) -> str:
    if isinstance(marker, Form):
        expected = UploadFile if isinstance(marker, File) else FormData
        if _optional_base(annotation) is not expected:
            raise TypeError(f"{type(marker).__name__}() is for {expected.__name__} parameters, not {name}: {annotation!r}")
    if marker is not None:
        return "json" if isinstance(marker, Body) else marker.location
    base = _optional_base(annotation)
    if (inspect.isclass(base) and issubclass(base, connection)) or name in (("request",) if connection is Request else ("websocket", "ws")):
        return "connection"
    if name in path_names:
        return "path"
    if base is Identity:
        return "identity"
    if base is BackgroundTasks:
        return "background"
    if connection is Request:
        if base is bytes:
            return "body"
        if base is FormData:
            return "form"
        if base is UploadFile:
            return "file"
        if is_model(base):
            return "json"
    return "query"


class Signature:
    def __init__(self, handler: Any, path_names: set[str], connection: type):
        try:
            hints = typing.get_type_hints(handler, include_extras=True)
        except (NameError, TypeError):
            hints = {}
        self.parameters: list[Parameter] = []
        for name, param in inspect.signature(handler).parameters.items():
            annotation, marker, validated = _unwrap(hints.get(name, param.annotation))
            source = _source(name, annotation, marker, path_names, connection)
            needs_adapter = source in ("path", "query", "header", "cookie", "json") and (
                validated is not annotation or annotation not in _PASSTHROUGH
            )
            adapter = adapter_for(validated) if needs_adapter else None
            self.parameters.append(Parameter(name, source, annotation, param.default, marker, adapter))
        # the form is parsed once, so every parameter that reads it uses the same limits
        limits = [p.marker.limits for p in self.parameters if isinstance(p.marker, Form)]
        if any(other != limits[0] for other in limits):
            raise TypeError(f"{handler!r} gives different form limits on different parameters")
        form_limits = limits[0] if limits else {}
        self._readers = [
            (p, _READERS[p.source](p, form_limits) if p.source in ("form", "file") else _READERS[p.source](p), p.source in _BODIES)
            for p in self.parameters
        ]
        bodies = [p for p in self.parameters if p.source in _BODIES]
        if len(bodies) > 1 and not all(p.source in ("form", "file") for p in bodies):
            raise TypeError(f"{handler!r} reads the request body more than one way: {[p.name for p in bodies]}")
        self.reads_body = bool(bodies)
        self.uses_background = any(p.source == "background" for p in self.parameters)
        self.returns = hints.get("return", inspect.signature(handler).return_annotation)

    def bind_now(self, conn: Any) -> dict[str, Any]:
        """`bind` for a handler that reads no body, which has nothing to wait for."""
        kwargs: dict[str, Any] = {}
        errors: list[dict[str, Any]] = []
        for p, read, _ in self._readers:
            try:
                value = read(conn)
            except ValidationFailure as e:
                errors += [{**err, "loc": [*p.location, *err["loc"]]} for err in e.errors]
                continue
            if value is MISSING:
                if p.required:
                    errors.append({"type": "missing", "loc": list(p.location), "msg": "Field required", "input": None})
                    continue
                value = p.default
            kwargs[p.name] = value
        if errors:
            raise RequestValidationError(errors)
        return kwargs

    async def bind(self, conn: Any) -> dict[str, Any]:
        if not self.reads_body:
            return self.bind_now(conn)
        kwargs: dict[str, Any] = {}
        errors: list[dict[str, Any]] = []
        for p, read, is_body in self._readers:
            try:
                value = read(conn)
                if is_body:
                    value = await value
            except ValidationFailure as e:
                errors += [{**err, "loc": [*p.location, *err["loc"]]} for err in e.errors]
                continue
            if value is MISSING:
                if p.required:
                    errors.append({"type": "missing", "loc": list(p.location), "msg": "Field required", "input": None})
                    continue
                value = p.default
            kwargs[p.name] = value
        if errors:
            raise RequestValidationError(errors)
        return kwargs


def _connection(p: Parameter) -> Reader:
    def read(conn: Any) -> Any:
        return conn

    return read


def _background(p: Parameter) -> Reader:
    def read(conn: Any) -> Any:
        # the route attaches these to the response once the handler returns
        tasks = conn._background_tasks = BackgroundTasks()
        return tasks

    return read


def _identity(p: Parameter) -> Reader:
    required = p.required

    def read(conn: Any) -> Any:
        if conn.identity is None and required:
            raise Unauthorized()
        return conn.identity if conn.identity is not None else MISSING

    return read


def _path(p: Parameter) -> Reader:
    wire, adapter, annotation = p.wire, p.adapter, p.annotation
    # a value already of the type needs no validation, unless the type carries validators
    exact = isinstance(annotation, type) and adapter is not None and adapter.annotation is annotation

    def read(conn: Any) -> Any:
        value = conn.path_params[wire]
        if adapter is None or (exact and isinstance(value, annotation)):
            return value
        return adapter.validate(value)

    return read


def _lookup(p: Parameter, values: Callable[[Any], Any], multi: bool) -> Reader:
    wire, adapter = p.wire, p.adapter

    def read(conn: Any) -> Any:
        raw = (values(conn).getall(wire) or MISSING) if multi else values(conn).get(wire, MISSING)
        if raw is MISSING or adapter is None:
            return raw
        return adapter.validate(raw)

    return read


def _query(p: Parameter) -> Reader:
    if p.adapter is None and not p.multi:
        # the common case, a plain string, without the generic lookup's extra call
        wire = p.wire

        def read(conn: Any) -> Any:
            return conn.query.get(wire, MISSING)

        return read
    return _lookup(p, attrgetter("query"), p.multi)


def _header(p: Parameter) -> Reader:
    return _lookup(p, attrgetter("headers"), p.multi)


def _cookie(p: Parameter) -> Reader:
    return _lookup(p, attrgetter("cookies"), False)


def _json(p: Parameter) -> Reader:
    adapter = p.adapter

    async def read(conn: Any) -> Any:
        # a body the backend already holds is used without waiting on `body()`
        body = conn._body
        if body is None:
            body = await conn.body()
        if not body:
            return MISSING
        return parse_json(body) if adapter is None else adapter.validate_json(body)

    return read


def _body(p: Parameter) -> Reader:
    async def read(conn: Any) -> Any:
        return await conn.body()

    return read


def _form(p: Parameter, limits: dict[str, int]) -> Reader:
    async def read(conn: Any) -> Any:
        return await conn.form(**limits)

    return read


def _file(p: Parameter, limits: dict[str, int]) -> Reader:
    wire = p.wire

    async def read(conn: Any) -> Any:
        upload = (await conn.form(**limits)).get(wire)
        return upload if isinstance(upload, UploadFile) else MISSING

    return read


_READERS: dict[str, Callable[..., Reader]] = {
    "connection": _connection,
    "identity": _identity,
    "background": _background,
    "path": _path,
    "query": _query,
    "header": _header,
    "cookie": _cookie,
    "json": _json,
    "body": _body,
    "form": _form,
    "file": _file,
}
