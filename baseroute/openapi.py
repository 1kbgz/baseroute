"""OpenAPI 3.1 schema generation, and Swagger UI / ReDoc pages for frameworks without their own."""

import enum
import inspect
import itertools
import json
import re
from collections.abc import Mapping, Sequence
from http import HTTPStatus
from typing import TYPE_CHECKING, Any

from .models import adapter_for, jsonable
from .responses import HTMLResponse, JSONResponse

if TYPE_CHECKING:
    from .router import CompiledRoute, Operation, Router

__all__ = ("OpenAPI", "merge_schema")

_CONVERTER_SCHEMAS = {
    "str": {"type": "string"},
    "path": {"type": "string"},
    "int": {"type": "integer"},
    "float": {"type": "number"},
    "uuid": {"type": "string", "format": "uuid"},
}
_TEXT_TYPES = {str: "text/plain", bytes: "application/octet-stream"}
_VALIDATION_SCHEMAS = {
    "ValidationError": {
        "title": "ValidationError",
        "type": "object",
        "required": ["loc", "msg", "type"],
        "properties": {
            "loc": {"title": "Location", "type": "array", "items": {"anyOf": [{"type": "string"}, {"type": "integer"}]}},
            "msg": {"title": "Message", "type": "string"},
            "type": {"title": "Error Type", "type": "string"},
            "input": {"title": "Input"},
        },
    },
    "HTTPValidationError": {
        "title": "HTTPValidationError",
        "type": "object",
        "properties": {"detail": {"title": "Detail", "type": "array", "items": {"$ref": "#/components/schemas/ValidationError"}}},
    },
}

_SWAGGER_UI = """<!DOCTYPE html>
<html>
<head>
<title>{title}</title>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/swagger-ui-dist@5/swagger-ui.css">
</head>
<body>
<div id="swagger-ui"></div>
<script src="https://cdn.jsdelivr.net/npm/swagger-ui-dist@5/swagger-ui-bundle.js"></script>
<script>
window.ui = SwaggerUIBundle({{url: {url}, dom_id: "#swagger-ui", deepLinking: true, persistAuthorization: true}});
</script>
</body>
</html>
"""

_REDOC = """<!DOCTYPE html>
<html>
<head>
<title>{title}</title>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>body {{ margin: 0; padding: 0; }}</style>
</head>
<body>
<redoc spec-url={url}></redoc>
<script src="https://cdn.jsdelivr.net/npm/redoc@2/bundles/redoc.standalone.js"></script>
</body>
</html>
"""


def _jsonable_default(value: Any) -> Any:
    value = jsonable(value.value if isinstance(value, enum.Enum) else value)
    try:
        json.dumps(value)
    except (TypeError, ValueError):
        return None
    return value


def _name(op: "Operation") -> str:
    return getattr(op.handler, "__name__", "handler")


def _operation_id(op: "Operation", path: str) -> str:
    return op.info.operation_id or re.sub(r"\W", "_", f"{_name(op)}{path}_{op.method.lower()}")


def _parameter(p: Any, components: dict[str, Any], converters: Mapping[str, str]) -> dict[str, Any]:
    schema: dict[str, Any]
    if p.adapter is not None:
        schema = p.adapter.schema(components)
    elif p.source == "path":
        schema = dict(_CONVERTER_SCHEMAS[converters[p.wire]])
    else:
        schema = {"type": "string"} if p.annotation is str else {}
    if not p.required:
        default = _jsonable_default(p.default)
        if default is not None:
            schema["default"] = default
    marker = p.marker
    if marker is not None and marker.examples:
        schema["examples"] = list(marker.examples)
    out: dict[str, Any] = {"name": p.wire, "in": p.source, "required": p.source == "path" or p.required, "schema": schema}
    if marker is not None and marker.description:
        out["description"] = marker.description
    if marker is not None and marker.deprecated:
        out["deprecated"] = True
    return out


def _request_body(parameters: list[Any], components: dict[str, Any]) -> dict[str, Any] | None:
    json_body = [p for p in parameters if p.source == "json"]
    if json_body:
        p = json_body[0]
        schema = p.adapter.schema(components) if p.adapter is not None else {}
        body: dict[str, Any] = {"required": p.required, "content": {getattr(p.marker, "media_type", "application/json"): {"schema": schema}}}
        if p.marker is not None and p.marker.description:
            body["description"] = p.marker.description
        return body
    form = [p for p in parameters if p.source in ("form", "file")]
    if form:
        files = [p for p in form if p.source == "file"]
        schema: dict[str, Any] = {"type": "object", "properties": {p.wire: {"type": "string", "format": "binary"} for p in files}}
        required = [p.wire for p in files if p.required]
        if required:
            schema["required"] = required
        if any(p.source == "form" for p in form):
            schema["additionalProperties"] = True
        return {"required": True, "content": {"multipart/form-data": {"schema": schema}}}
    if any(p.source == "body" for p in parameters):
        return {"required": True, "content": {"application/octet-stream": {"schema": {"type": "string", "format": "binary"}}}}
    return None


def _response_content(model: Any, components: dict[str, Any]) -> dict[str, Any] | None:
    if model is inspect.Parameter.empty or model is None or model is type(None):
        return None
    if model in _TEXT_TYPES:
        return {_TEXT_TYPES[model]: {"schema": {"type": "string"}}}
    if inspect.isclass(model) and model.__module__.startswith("baseroute"):
        return None
    try:
        return {"application/json": {"schema": adapter_for(model).schema(components)}}
    except TypeError:
        return None


def _responses(op: "Operation", components: dict[str, Any]) -> dict[str, Any]:
    status = str(op.info.status or 200)
    model = op.info.response_model if op.info.response_model is not None else op.signature.returns
    success: dict[str, Any] = {"description": HTTPStatus(int(status)).phrase if status != "200" else "Successful Response"}
    content = _response_content(model, components)
    if content:
        success["content"] = content
    responses: dict[str, Any] = {status: success}
    for code, value in op.info.responses.items():
        if isinstance(value, Mapping):
            value = dict(value)
            model = value.pop("model", None)
            value.setdefault("description", HTTPStatus(int(code)).phrase)
            if model is not None:
                value["content"] = {"application/json": {"schema": adapter_for(model).schema(components)}}
        else:
            value = {"description": HTTPStatus(int(code)).phrase, "content": {"application/json": {"schema": adapter_for(value).schema(components)}}}
        responses[str(code)] = value
    # path parameters are converted before validation and give 404 when they don't match
    validated = [p for p in op.signature.parameters if p.source in ("query", "header", "cookie", "json", "file")]
    if validated and "422" not in responses:
        components.update(_VALIDATION_SCHEMAS)
        responses["422"] = {
            "description": "Validation Error",
            "content": {"application/json": {"schema": {"$ref": "#/components/schemas/HTTPValidationError"}}},
        }
    return responses


def _security(op: "Operation", schemes: dict[str, Any]) -> list[dict[str, list[str]]] | None:
    alternatives_per_middleware = []
    for mw in op.middleware:
        mw_schemes, alternatives = mw.openapi_security()
        if alternatives:
            schemes.update(mw_schemes)
            alternatives_per_middleware.append(alternatives)
    if not alternatives_per_middleware:
        return None
    # every middleware must pass (AND); each offers alternatives (OR)
    combined = []
    for choice in itertools.product(*alternatives_per_middleware):
        requirement: dict[str, list[str]] = {}
        for part in choice:
            for name, scopes in part.items():
                requirement[name] = sorted({*requirement.get(name, []), *scopes})
        if requirement not in combined:
            combined.append(requirement)
    return combined


def build_paths(routes: Sequence["CompiledRoute"]) -> dict[str, Any]:
    """The `paths` and `components` of an OpenAPI document describing `routes`."""
    paths: dict[str, Any] = {}
    components: dict[str, Any] = {}
    schemes: dict[str, Any] = {}
    for route in routes:
        converters = dict(route.pattern.params)
        path = route.pattern.render("starlette").replace(":path}", "}")
        for method, op in route.operations.items():
            if not op.info.include_in_schema:
                continue
            operation: dict[str, Any] = {
                "summary": op.info.summary or _name(op).replace("_", " ").strip().title(),
                "operationId": _operation_id(op, path),
            }
            description = op.info.description or inspect.getdoc(op.handler)
            if description:
                operation["description"] = description
            if op.info.tags:
                operation["tags"] = list(op.info.tags)
            if op.info.deprecated:
                operation["deprecated"] = True
            parameters = [_parameter(p, components, converters) for p in op.signature.parameters if p.source in ("path", "query", "header", "cookie")]
            if parameters:
                operation["parameters"] = parameters
            body = _request_body(op.signature.parameters, components)
            if body:
                operation["requestBody"] = body
            operation["responses"] = _responses(op, components)
            security = _security(op, schemes)
            if security:
                operation["security"] = security
            paths.setdefault(path, {})[method.lower()] = operation
    out: dict[str, Any] = {"paths": paths}
    if components or schemes:
        out["components"] = {}
        if components:
            out["components"]["schemas"] = dict(sorted(components.items()))
        if schemes:
            out["components"]["securitySchemes"] = schemes
    return out


def merge_schema(target: dict[str, Any], fragment: Mapping[str, Any]) -> dict[str, Any]:
    """Merge paths, components, and tags from `fragment` into the OpenAPI document `target`."""
    for path, operations in fragment.get("paths", {}).items():
        target.setdefault("paths", {}).setdefault(path, {}).update(operations)
    for kind, entries in fragment.get("components", {}).items():
        target.setdefault("components", {}).setdefault(kind, {}).update(entries)
    names = {t["name"] for t in target.get("tags", [])}
    for tag in fragment.get("tags", []):
        if tag["name"] not in names:
            target.setdefault("tags", []).append(tag)
    return target


class OpenAPI:
    """Describe a router as an OpenAPI 3.1 document and, on frameworks without built-in docs, serve it.

    Pass to `router.apply(app, openapi=OpenAPI(...))`. FastAPI, Robyn and Litestar already serve docs, so there the
    routes are added to the framework's own document instead and the URLs here are not used.
    Set any URL to None to skip serving it.
    """

    def __init__(
        self,
        title: str = "API",
        version: str = "0.1.0",
        *,
        description: str | None = None,
        servers: Sequence[Mapping[str, Any]] = (),
        tags: Sequence[Mapping[str, Any]] = (),
        openapi_url: str | None = "/openapi.json",
        docs_url: str | None = "/docs",
        redoc_url: str | None = "/redoc",
    ):
        self.title = title
        self.version = version
        self.description = description
        self.servers = list(servers)
        self.tags = list(tags)
        self.openapi_url = openapi_url
        self.docs_url = docs_url
        self.redoc_url = redoc_url

    def schema(self, routes: "Sequence[CompiledRoute] | Router") -> dict[str, Any]:
        if not isinstance(routes, Sequence):
            routes = routes.compile()[0]
        info: dict[str, Any] = {"title": self.title, "version": self.version}
        if self.description:
            info["description"] = self.description
        document: dict[str, Any] = {"openapi": "3.1.0", "info": info}
        if self.servers:
            document["servers"] = self.servers
        document.update(build_paths(routes))
        if self.tags:
            document["tags"] = self.tags
        return document

    def router(self, routes: "Sequence[CompiledRoute]") -> "Router":
        """A router serving the document, Swagger UI, and ReDoc for `routes`."""
        from .router import Router

        router = Router()
        cache: dict[str, Any] = {}

        def document() -> JSONResponse:
            if "schema" not in cache:
                cache["schema"] = self.schema(routes)
            return JSONResponse(cache["schema"])

        url = json.dumps(self.openapi_url)
        if self.openapi_url:
            router.get(self.openapi_url, include_in_schema=False)(document)
        if self.openapi_url and self.docs_url:
            router.get(self.docs_url, include_in_schema=False)(lambda: HTMLResponse(_SWAGGER_UI.format(title=self.title, url=url)))
        if self.openapi_url and self.redoc_url:
            router.get(self.redoc_url, include_in_schema=False)(lambda: HTMLResponse(_REDOC.format(title=self.title, url=url)))
        return router
