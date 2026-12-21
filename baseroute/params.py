from dataclasses import dataclass
from typing import Any, ClassVar

__all__ = ("Body", "Cookie", "Header", "Param", "Path", "Query")


@dataclass(frozen=True)
class Param:
    """Where a handler parameter comes from, for use with `typing.Annotated`.

    `alias` is the name on the wire when it differs from the parameter name.
    `description`, `examples`, and `deprecated` appear in the OpenAPI schema.
    """

    location: ClassVar[str] = ""
    alias: str | None = None
    description: str | None = None
    examples: tuple[Any, ...] = ()
    deprecated: bool = False

    def wire_name(self, name: str) -> str:
        return self.alias or name


@dataclass(frozen=True)
class Query(Param):
    location: ClassVar[str] = "query"


@dataclass(frozen=True)
class Path(Param):
    location: ClassVar[str] = "path"


@dataclass(frozen=True)
class Cookie(Param):
    location: ClassVar[str] = "cookie"


@dataclass(frozen=True)
class Header(Param):
    """A request header. Without an alias, underscores in the parameter name become hyphens."""

    location: ClassVar[str] = "header"
    convert_underscores: bool = True

    def wire_name(self, name: str) -> str:
        return self.alias or (name.replace("_", "-") if self.convert_underscores else name)


@dataclass(frozen=True)
class Body(Param):
    """The JSON request body. Only one parameter per handler may come from the body."""

    location: ClassVar[str] = "body"
    media_type: str = "application/json"
