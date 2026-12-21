"""Work out once, per handler, where each parameter comes from, then bind connections to keyword arguments."""

import inspect
import json
import typing
from dataclasses import dataclass
from typing import Annotated, Any

from .connection import Identity
from .datastructures import FormData, UploadFile
from .exceptions import RequestValidationError, Unauthorized
from .models import Adapter, ValidationFailure, adapter_for, is_model
from .params import Body, Param
from .requests import Request

__all__ = ("Parameter", "Signature")

MISSING = inspect.Parameter.empty
_PASSTHROUGH = (MISSING, Any, str)
_MULTI = (list, tuple, set, frozenset)


@dataclass
class Parameter:
    name: str
    source: str
    """One of: connection, identity, path, query, header, cookie, json, body, form, file."""
    annotation: Any
    default: Any
    marker: Param | None
    adapter: Adapter | None

    @property
    def wire(self) -> str:
        return self.marker.wire_name(self.name) if self.marker else self.name

    @property
    def required(self) -> bool:
        return self.default is MISSING

    @property
    def location(self) -> list[str]:
        """The start of `loc` in validation errors: ["body"] for the JSON body, else [source, wire name]."""
        return ["body"] if self.source == "json" else [self.source, self.wire]

    @property
    def multi(self) -> bool:
        return typing.get_origin(self.annotation) in _MULTI


def _unwrap(annotation: Any) -> tuple[Any, Param | None]:
    if typing.get_origin(annotation) is Annotated:
        base, *extra = typing.get_args(annotation)
        markers = [m for m in extra if isinstance(m, Param)]
        return base, markers[0] if markers else None
    return annotation, None


def _optional_base(annotation: Any) -> Any:
    args = [a for a in typing.get_args(annotation) if a is not type(None)]
    return args[0] if len(args) == 1 and type(None) in typing.get_args(annotation) else annotation


def _source(name: str, annotation: Any, marker: Param | None, path_names: set[str], connection: type) -> str:
    if marker is not None:
        return "json" if isinstance(marker, Body) else marker.location
    base = _optional_base(annotation)
    if (inspect.isclass(base) and issubclass(base, connection)) or name in (("request",) if connection is Request else ("websocket", "ws")):
        return "connection"
    if name in path_names:
        return "path"
    if base is Identity:
        return "identity"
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
            annotation, marker = _unwrap(hints.get(name, param.annotation))
            source = _source(name, annotation, marker, path_names, connection)
            needs_adapter = source in ("path", "query", "header", "cookie", "json") and annotation not in _PASSTHROUGH
            adapter = adapter_for(annotation) if needs_adapter else None
            self.parameters.append(Parameter(name, source, annotation, param.default, marker, adapter))
        bodies = [p for p in self.parameters if p.source in ("json", "body", "form", "file")]
        if len(bodies) > 1 and not all(p.source in ("form", "file") for p in bodies):
            raise TypeError(f"{handler!r} reads the request body more than one way: {[p.name for p in bodies]}")
        self.returns = hints.get("return", inspect.signature(handler).return_annotation)

    async def bind(self, conn: Any) -> dict[str, Any]:
        kwargs: dict[str, Any] = {}
        errors: list[dict[str, Any]] = []
        for p in self.parameters:
            try:
                value = await self._value(p, conn)
            except ValidationFailure as e:
                errors += [{**err, "loc": [*p.location, *err["loc"]]} for err in e.errors]
                continue
            if value is MISSING:
                if p.required:
                    errors.append({"type": "missing", "loc": p.location, "msg": "Field required", "input": None})
                    continue
                value = p.default
            kwargs[p.name] = value
        if errors:
            raise RequestValidationError(errors)
        return kwargs

    async def _value(self, p: Parameter, conn: Any) -> Any:
        if p.source == "connection":
            return conn
        if p.source == "identity":
            if conn.identity is None and p.required:
                raise Unauthorized()
            return conn.identity if conn.identity is not None else MISSING
        if p.source == "path":
            value = conn.path_params[p.wire]
            if p.adapter is None or (inspect.isclass(p.annotation) and isinstance(value, p.annotation)):
                return value
            return p.adapter.validate(value)
        if p.source in ("query", "header", "cookie"):
            values = conn.query if p.source == "query" else conn.headers if p.source == "header" else conn.cookies
            if p.multi and p.source != "cookie":
                raw: Any = values.getall(p.wire) or MISSING
            else:
                raw = values.get(p.wire, MISSING)
            if raw is MISSING or p.adapter is None:
                return raw
            return p.adapter.validate(raw)
        if p.source == "body":
            return await conn.body()
        if p.source == "form":
            return await conn.form()
        if p.source == "file":
            upload = (await conn.form()).get(p.wire)
            return upload if isinstance(upload, UploadFile) else MISSING
        body = await conn.body()
        if not body:
            return MISSING
        try:
            data = json.loads(body)
        except ValueError as e:
            raise ValidationFailure(
                [{"type": "json_invalid", "loc": [], "msg": f"JSON decode error: {e}", "input": body.decode(errors="replace")}]
            ) from None
        return data if p.adapter is None else p.adapter.validate(data)
