"""Validation, serialization, and JSON schema for annotated types.

pydantic handles models, dataclasses, TypedDicts, enums, and standard types; msgspec handles Structs.
Without either installed, plain `str`, `int`, `float`, `bool`, `dict`, `list`, and `Any` still work.
"""

import dataclasses
import enum
import importlib.util
import inspect
import json
import types
import typing
from typing import Any

__all__ = ("Adapter", "ValidationFailure", "adapter_for", "is_model", "jsonable", "parse_json")

_HAS_PYDANTIC = importlib.util.find_spec("pydantic") is not None
_HAS_MSGSPEC = importlib.util.find_spec("msgspec") is not None
_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}


class ValidationFailure(Exception):
    """Raised by `Adapter.validate`. `errors` follows pydantic's shape: dicts with type, loc, msg, input."""

    def __init__(self, errors: list[dict[str, Any]]):
        self.errors = errors
        super().__init__(errors)


def parse_json(body: bytes) -> Any:
    try:
        return json.loads(body)
    except ValueError as e:
        raise ValidationFailure(
            [{"type": "json_invalid", "loc": [], "msg": f"JSON decode error: {e}", "input": body.decode(errors="replace")}]
        ) from None


def _is_struct(annotation: Any) -> bool:
    if not _HAS_MSGSPEC:
        return False
    import msgspec

    if inspect.isclass(annotation) and issubclass(annotation, msgspec.Struct):
        return True
    return any(_is_struct(arg) for arg in typing.get_args(annotation))


def is_model(annotation: Any) -> bool:
    """True for types read from a JSON body: models, dataclasses, TypedDicts, Structs, dicts, and lists of those."""
    origin = typing.get_origin(annotation)
    if origin in (list, dict, tuple, set, frozenset) or annotation in (dict, list):
        return True
    if origin in (typing.Union, types.UnionType):
        return any(is_model(a) for a in typing.get_args(annotation) if a is not type(None))
    if not inspect.isclass(annotation):
        return False
    if dataclasses.is_dataclass(annotation) or typing.is_typeddict(annotation) or _is_struct(annotation):
        return True
    if _HAS_PYDANTIC:
        import pydantic

        return issubclass(annotation, pydantic.BaseModel)
    return False


def jsonable(value: Any) -> Any:
    """Convert model instances (pydantic, dataclass, msgspec) to JSON-compatible values; leave others alone."""
    if _HAS_PYDANTIC:
        import pydantic

        if isinstance(value, pydantic.BaseModel):
            return value.model_dump(mode="json")
    if _HAS_MSGSPEC:
        import msgspec

        if isinstance(value, msgspec.Struct):
            return msgspec.to_builtins(value)
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        if _HAS_PYDANTIC:
            import pydantic

            return pydantic.TypeAdapter(type(value)).dump_python(value, mode="json")
        return dataclasses.asdict(value)
    return value


class Adapter:
    """Validate raw values into `annotation`, dump instances to JSON-compatible values, and describe the type as JSON schema."""

    def __init__(self, annotation: Any):
        self.annotation = annotation

    def validate(self, value: Any) -> Any:
        raise NotImplementedError

    def validate_json(self, body: bytes) -> Any:
        """Validate a JSON document. Errors are those of `parse_json` then `validate`."""
        return self.validate(parse_json(body))

    def dump(self, value: Any) -> Any:
        raise NotImplementedError

    def schema(self, components: dict[str, Any]) -> dict[str, Any]:
        """Return the JSON schema, adding referenced definitions to `components`."""
        raise NotImplementedError


class _PydanticAdapter(Adapter):
    def __init__(self, annotation: Any):
        import pydantic

        super().__init__(annotation)
        self.adapter = pydantic.TypeAdapter(annotation)
        self.error = pydantic.ValidationError

    def validate(self, value: Any) -> Any:
        try:
            return self.adapter.validate_python(value, from_attributes=True)
        except self.error as e:
            raise ValidationFailure([{k: err[k] for k in ("type", "loc", "msg", "input")} for err in e.errors(include_url=False)]) from None

    def validate_json(self, body: bytes) -> Any:
        try:
            return self.adapter.validate_json(body)
        except self.error:
            # parse with the json module instead, so errors read the same as for other adapters
            return super().validate_json(body)

    def dump(self, value: Any) -> Any:
        return self.adapter.dump_python(value, mode="json")

    def schema(self, components: dict[str, Any]) -> dict[str, Any]:
        schema = self.adapter.json_schema(ref_template="#/components/schemas/{model}")
        components.update(schema.pop("$defs", {}))
        # named types (models, dataclasses, TypedDicts, enums) become shared components, as nested ones already are
        if inspect.isclass(self.annotation) and self.annotation.__module__ != "builtins" and (schema.get("type") == "object" or "enum" in schema):
            components[self.annotation.__name__] = schema
            return {"$ref": f"#/components/schemas/{self.annotation.__name__}"}
        return schema


class _MsgspecAdapter(Adapter):
    def __init__(self, annotation: Any):
        import msgspec

        super().__init__(annotation)
        self.decoder = msgspec.json.Decoder(annotation, strict=False)
        self.error = msgspec.DecodeError

    def validate(self, value: Any) -> Any:
        import msgspec

        try:
            return msgspec.convert(value, self.annotation, strict=False)
        except msgspec.ValidationError as e:
            message = str(e)
            path = message.rpartition(" - at `$")[2].rstrip("`") if " - at `$" in message else ""
            loc = [p.strip("[]") for p in path.replace("[", ".[").split(".") if p]
            raise ValidationFailure([{"type": "value_error", "loc": loc, "msg": message.split(" - at ")[0], "input": value}]) from None

    def validate_json(self, body: bytes) -> Any:
        try:
            return self.decoder.decode(body)
        except self.error:
            # parse with the json module instead, so errors carry the parsed input
            return super().validate_json(body)

    def dump(self, value: Any) -> Any:
        import msgspec

        return msgspec.to_builtins(value)

    def schema(self, components: dict[str, Any]) -> dict[str, Any]:
        import msgspec

        (schema,), defs = msgspec.json.schema_components([self.annotation], ref_template="#/components/schemas/{name}")
        components.update(defs)
        return schema


_PLAIN_SCHEMAS: dict[Any, dict[str, Any]] = {
    str: {"type": "string"},
    int: {"type": "integer"},
    float: {"type": "number"},
    bool: {"type": "boolean"},
    dict: {"type": "object"},
    list: {"type": "array", "items": {}},
    bytes: {"type": "string", "format": "binary"},
}


class _PlainAdapter(Adapter):
    """Used without pydantic, for the handful of types that need no library."""

    def validate(self, value: Any) -> Any:
        kind = self.annotation
        try:
            if kind is bool and isinstance(value, str):
                if value.lower() in _TRUE | _FALSE:
                    return value.lower() in _TRUE
                raise ValueError(value)
            if kind in (int, float) and isinstance(value, (str, int, float)) and not isinstance(value, bool):
                return kind(value)
            if isinstance(kind, type) and issubclass(kind, enum.Enum):
                return kind(value)
        except ValueError:
            raise ValidationFailure(
                [{"type": "value_error", "loc": [], "msg": f"invalid {getattr(kind, '__name__', kind)}", "input": value}]
            ) from None
        if kind in (str, dict, list) and not isinstance(value, kind):
            raise ValidationFailure([{"type": "type_error", "loc": [], "msg": f"expected {kind.__name__}", "input": value}])
        return value

    def dump(self, value: Any) -> Any:
        return value.value if isinstance(value, enum.Enum) else value

    def schema(self, components: dict[str, Any]) -> dict[str, Any]:
        kind = self.annotation
        if isinstance(kind, type) and issubclass(kind, enum.Enum):
            return {"enum": [m.value for m in kind]}
        return dict(_PLAIN_SCHEMAS.get(kind, {}))


def adapter_for(annotation: Any) -> Adapter:
    if annotation is inspect.Parameter.empty:
        annotation = Any
    if _is_struct(annotation):
        return _MsgspecAdapter(annotation)
    if _HAS_PYDANTIC:
        return _PydanticAdapter(annotation)
    plain = annotation is Any or annotation in _PLAIN_SCHEMAS or (isinstance(annotation, type) and issubclass(annotation, enum.Enum))
    if not plain:
        raise TypeError(f"install pydantic to use {annotation!r} as a parameter or response type")
    return _PlainAdapter(annotation)
