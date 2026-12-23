from dataclasses import dataclass
from typing import Any, ClassVar

__all__ = ("Body", "Cookie", "File", "Form", "Header", "Param", "Path", "Query")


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


@dataclass(frozen=True)
class Form(Param):
    """A `FormData` parameter, with the limits `Request.form` applies when it parses the form.

    Every `Form` and `File` marker on one handler must give the same limits.
    """

    location: ClassVar[str] = "form"
    max_files: int = 1000
    max_fields: int = 1000
    max_part_size: int = 1024 * 1024

    @property
    def limits(self) -> dict[str, int]:
        return {"max_files": self.max_files, "max_fields": self.max_fields, "max_part_size": self.max_part_size}


@dataclass(frozen=True)
class File(Form):
    """An `UploadFile` parameter. `alias` is the form field name; the limits are those of `Form`."""

    location: ClassVar[str] = "file"
