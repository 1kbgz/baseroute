import enum
import json
from dataclasses import dataclass
from typing import Annotated, Generic, TypeVar

import msgspec
import pytest
from openapi_spec_validator import validate
from pydantic import BaseModel, Field, computed_field
from typing_extensions import TypedDict  # pydantic needs this TypedDict before Python 3.12

from baseroute import Body, Cookie, Header, Middleware, OpenAPI, Path, Query, Response, Router, UploadFile
from baseroute.models import _PlainAdapter, adapter_for, jsonable
from baseroute.openapi import merge_schema
from baseroute.tests.test_router import call


class Size(enum.Enum):
    small = "s"
    large = "l"


class Pet(BaseModel):
    name: str
    age: int = Field(ge=0)
    size: Size = Size.small


@dataclass
class Point:
    x: int
    y: int


class Event(msgspec.Struct):
    kind: str
    at: int


class Totals(TypedDict):
    count: int


class Error(BaseModel):
    message: str


class Note(BaseModel):
    text: str = Field(serialization_alias="body")

    @computed_field
    @property
    def length(self) -> int:
        return len(self.text)


T = TypeVar("T")


class Page(BaseModel, Generic[T]):
    items: list[T]


# two models named Item, from different modules
ShopItem = type("Item", (BaseModel,), {"__annotations__": {"sku": str}, "__module__": "shop.models"})
StockItem = type("Item", (BaseModel,), {"__annotations__": {"count": int}, "__module__": "stock.models"})


def document(router: Router) -> dict:
    schema = OpenAPI(title="Pets", version="2.0", description="pet store").schema(router)
    validate(schema)
    return schema


def test_document_info_and_paths():
    router = Router(prefix="/v1")

    @router.get("/pets/{pet_id:int}", tags=["pets"])
    def read_pet(pet_id: int) -> Pet:
        """Read one pet."""
        return Pet(name="a", age=1)

    schema = document(router)
    assert schema["openapi"] == "3.1.0"
    assert schema["info"] == {"title": "Pets", "version": "2.0", "description": "pet store"}
    operation = schema["paths"]["/v1/pets/{pet_id}"]["get"]
    assert operation["summary"] == "Read Pet"
    assert operation["description"] == "Read one pet."
    assert operation["operationId"] == "read_pet_v1_pets__pet_id__get"
    assert operation["tags"] == ["pets"]
    assert operation["parameters"] == [{"name": "pet_id", "in": "path", "required": True, "schema": {"type": "integer"}}]
    assert operation["responses"]["200"]["content"]["application/json"]["schema"] == {"$ref": "#/components/schemas/Pet"}
    assert set(schema["components"]["schemas"]) == {"Pet", "Size"}


def test_document_servers_tags_and_merge():
    router = Router()

    @router.get("/pets", tags=["pets"])
    def list_pets(after: object = object(), limit: int = 10) -> list[str]:
        return []

    schema = OpenAPI(servers=[{"url": "https://api.example.com"}], tags=[{"name": "pets"}]).schema(router)
    assert schema["servers"] == [{"url": "https://api.example.com"}]
    # a default that is not JSON is left out
    assert [p.get("schema", {}).get("default") for p in schema["paths"]["/pets"]["get"]["parameters"]] == [None, 10]
    merged = merge_schema({"tags": [{"name": "pets"}]}, schema | {"tags": [{"name": "pets"}, {"name": "owners"}]})
    assert merged["tags"] == [{"name": "pets"}, {"name": "owners"}]
    assert "/pets" in merged["paths"]
    assert call(router, "GET", "/pets").body == b"[]"


def test_merge_renames_a_schema_whose_name_is_taken():
    target = {"components": {"schemas": {"Pet": {"type": "string"}, "Owner": {"type": "object"}}}}
    fragment = {
        "paths": {
            "/pets": {
                "get": {
                    "responses": {
                        "200": {"content": {"application/json": {"schema": {"anyOf": [{"$ref": "#/components/schemas/Pet"}, {"type": "null"}]}}}}
                    }
                }
            }
        },
        "components": {
            "schemas": {
                "Pet": {"type": "object", "properties": {"owner": {"$ref": "#/components/schemas/Owner"}}},
                "Owner": {"type": "object"},
            }
        },
    }
    merged = merge_schema(target, fragment)
    schemas = merged["components"]["schemas"]
    # the existing definitions are kept; an identical one is shared, a different one gets the next free name
    assert schemas["Pet"] == {"type": "string"}
    assert schemas["Pet2"]["properties"]["owner"] == {"$ref": "#/components/schemas/Owner"}
    assert set(schemas) == {"Pet", "Pet2", "Owner"}
    response = merged["paths"]["/pets"]["get"]["responses"]["200"]["content"]["application/json"]["schema"]
    assert response == {"anyOf": [{"$ref": "#/components/schemas/Pet2"}, {"type": "null"}]}
    assert fragment["components"]["schemas"]["Pet"]["type"] == "object"


def test_route_options():
    router = Router()

    @router.post(
        "/pets",
        summary="Add a pet",
        description="Adds one pet.",
        operation_id="addPet",
        deprecated=True,
        status=201,
        responses={409: {"model": Error, "description": "Already exists"}, 404: Error},
    )
    def add(pet: Pet) -> Pet:
        return pet

    @router.get("/hidden", include_in_schema=False)
    def hidden():
        return {}

    schema = document(router)
    assert "/hidden" not in schema["paths"]
    operation = schema["paths"]["/pets"]["post"]
    assert (operation["summary"], operation["description"], operation["operationId"], operation["deprecated"]) == (
        "Add a pet",
        "Adds one pet.",
        "addPet",
        True,
    )
    assert operation["requestBody"] == {"required": True, "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Pet"}}}}
    assert set(operation["responses"]) == {"201", "409", "404", "422"}
    assert operation["responses"]["201"]["description"] == "Created"
    assert operation["responses"]["409"]["description"] == "Already exists"
    assert operation["responses"]["404"]["content"]["application/json"]["schema"] == {"$ref": "#/components/schemas/Error"}
    assert call(router, "POST", "/pets", body=b'{"name": "a", "age": 1}').status == 201


def test_route_name_openapi_extra_and_router_tags():
    router = Router(tags=["shop"])
    extra = {
        "x-kind": "list",
        "responses": {"200": {"description": "Items"}},
        "parameters": [{"name": "page", "in": "query", "schema": {"type": "integer"}}],
    }

    @router.get("/items", name="List all items", openapi_extra=extra)
    def items(q: str = "") -> list[str]:
        return []

    @router.get("/named", name="named_route", summary="Explicit")
    def named():
        return {}

    child = Router(tags=["child"])
    child.get("/c", tags=["route", "shop"])(lambda: 1)
    router.include(child, prefix="/sub", tags=["included"])
    schema = document(router)
    operation = schema["paths"]["/items"]["get"]
    assert (operation["summary"], operation["operationId"], operation["x-kind"]) == ("List All Items", "List_all_items_items_get", "list")
    # mappings merge and lists extend
    assert operation["responses"]["200"]["description"] == "Items"
    assert "content" in operation["responses"]["200"]
    assert [p["name"] for p in operation["parameters"]] == ["q", "page"]
    assert operation["tags"] == ["shop"]
    named_operation = schema["paths"]["/named"]["get"]
    assert (named_operation["summary"], named_operation["operationId"]) == ("Explicit", "named_route_named_get")
    assert schema["paths"]["/sub/c"]["get"]["tags"] == ["shop", "included", "child", "route"]
    (route, *_), _ = router.compile()
    assert route.operations["GET"].info.name == "List all items"
    # building the document again gives the same operation
    assert document(router)["paths"]["/items"]["get"] == operation


def register_models(app):
    @app.post("/notes")
    def add_note(note: Note) -> Note:
        return note

    @app.get("/page")
    def page() -> Page[Pet]:
        return Page(items=[])

    @app.get("/shop")
    def shop() -> ShopItem:
        return ShopItem(sku="a")

    @app.get("/stock")
    def stock() -> list[StockItem]:
        return []


def test_components_match_fastapi():
    from fastapi import FastAPI

    router = Router()
    register_models(router)
    app = FastAPI()
    register_models(app)
    ours = document(router)["components"]["schemas"]
    theirs = app.openapi()["components"]["schemas"]
    for name in ("HTTPValidationError", "ValidationError"):
        ours.pop(name), theirs.pop(name)
    assert ours == theirs
    # a model that serializes differently is split in two; one that does not keeps its name
    assert set(ours) == {"Note-Input", "Note-Output", "Page_Pet_", "Pet", "Size", "shop__models__Item", "stock__models__Item"}
    assert set(ours["Note-Output"]["properties"]) == {"body", "length"}
    operation = document(router)["paths"]["/notes"]["post"]
    assert operation["requestBody"]["content"]["application/json"]["schema"] == {"$ref": "#/components/schemas/Note-Input"}
    assert operation["responses"]["200"]["content"]["application/json"]["schema"] == {"$ref": "#/components/schemas/Note-Output"}
    # the response body matches its schema
    assert json.loads(call(router, "POST", "/notes", body=b'{"text": "abc"}').body) == {"body": "abc", "length": 3}


def test_annotated_metadata_in_schema():
    router = Router()

    @router.get("/items")
    def items(limit: Annotated[int, Field(gt=0, description="Page size"), Query(alias="n")] = 10):
        return []

    (parameter,) = document(router)["paths"]["/items"]["get"]["parameters"]
    assert parameter["name"] == "n"
    assert parameter["schema"] == {"type": "integer", "exclusiveMinimum": 0, "description": "Page size", "default": 10}


def test_parameter_markers():
    router = Router()

    @router.get("/search/{key}")
    def search(
        key: Annotated[str, Path(description="the key")],
        q: Annotated[str | None, Query(alias="query", examples=("cat",))] = None,
        tags: Annotated[list[int], Query()] = [],  # noqa: B006
        x_trace_id: Annotated[str, Header()] = "",
        session: Annotated[str | None, Cookie(deprecated=True)] = None,
        size: Size = Size.large,
    ):
        return {"q": q, "tags": tags, "trace": x_trace_id, "session": session, "size": size.value}

    parameters = {p["name"]: p for p in document(router)["paths"]["/search/{key}"]["get"]["parameters"]}
    assert parameters["key"]["description"] == "the key"
    assert parameters["query"]["schema"]["examples"] == ["cat"]
    assert parameters["tags"]["schema"] == {"type": "array", "items": {"type": "integer"}, "default": []}
    assert parameters["x-trace-id"]["in"] == "header"
    assert parameters["session"] == {**parameters["session"], "in": "cookie", "deprecated": True, "required": False}
    assert parameters["size"]["schema"] == {"$ref": "#/components/schemas/Size", "default": "l"}

    response = call(
        router,
        "GET",
        "/search/{key}",
        {"key": "k"},
        query=[("query", "dog"), ("tags", "1"), ("tags", "2"), ("size", "s")],
        headers={"x-trace-id": "t", "cookie": "session=abc"},
    )
    assert json.loads(response.body) == {"q": "dog", "tags": [1, 2], "trace": "t", "session": "abc", "size": "s"}


def test_validation_errors_are_collected():
    router = Router()

    @router.post("/pets")
    def add(pet: Pet, limit: int, x_token: Annotated[str, Header()]):
        return {}

    response = call(router, "POST", "/pets", body=b'{"name": "a", "age": -1}', query={"limit": "x"})
    assert response.status == 422
    errors = json.loads(response.body)["detail"]
    assert [e["loc"] for e in errors] == [["body", "age"], ["query", "limit"], ["header", "x-token"]]
    assert errors[2] == {"type": "missing", "loc": ["header", "x-token"], "msg": "Field required", "input": None}


def test_response_model_filters_and_validates():
    router = Router()

    @router.get("/pet", response_model=Pet)
    def pet():
        return {"name": "a", "age": 1, "secret": "x"}

    @router.get("/bad", response_model=Pet)
    def bad():
        return {"name": "a"}

    @router.get("/raw", response_model=Pet)
    def raw():
        return Response(b"raw")

    assert json.loads(call(router, "GET", "/pet").body) == {"name": "a", "age": 1, "size": "s"}
    with pytest.raises(Exception, match="age"):
        call(router, "GET", "/bad")
    assert call(router, "GET", "/raw").body == b"raw"


def test_dataclass_msgspec_and_typeddict_bodies():
    router = Router()

    @router.post("/points")
    def points(p: Point) -> list[Point]:
        return [p, p]

    @router.post("/events")
    def events(e: Event) -> Event:
        return e

    @router.post("/totals")
    def totals(t: Totals) -> Totals:
        return t

    assert json.loads(call(router, "POST", "/points", body=b'{"x": 1, "y": "2"}').body) == [{"x": 1, "y": 2}] * 2
    assert json.loads(call(router, "POST", "/events", body=b'{"kind": "k", "at": 3}').body) == {"kind": "k", "at": 3}
    bad_event = json.loads(call(router, "POST", "/events", body=b'{"kind": "k", "at": "x"}').body)["detail"]
    assert bad_event[0]["loc"] == ["body", "at"]
    assert call(router, "POST", "/totals", body=b'{"count": "x"}').status == 422

    schema = document(router)
    assert {"Point", "Event", "Totals"} <= set(schema["components"]["schemas"])
    assert schema["paths"]["/points"]["post"]["responses"]["200"]["content"]["application/json"]["schema"] == {
        "type": "array",
        "items": {"$ref": "#/components/schemas/Point"},
    }


def _json_error(body: str) -> str:
    # the wording of json's errors changes between Python versions
    with pytest.raises(json.JSONDecodeError) as e:
        json.loads(body)
    return f"JSON decode error: {e.value}"


@pytest.mark.parametrize(
    ("path", "body", "error"),
    [
        (
            "/pet",
            b"{nope",
            {
                "type": "json_invalid",
                "loc": ["body"],
                "msg": _json_error("{nope"),
                "input": "{nope",
            },
        ),
        ("/pet", b'{"name": 1, "age": 1}', {"type": "string_type", "loc": ["body", "name"], "msg": "Input should be a valid string", "input": 1}),
        ("/pet", b'{"age": 1}', {"type": "missing", "loc": ["body", "name"], "msg": "Field required", "input": {"age": 1}}),
        ("/pet", b"", {"type": "missing", "loc": ["body"], "msg": "Field required", "input": None}),
        (
            "/pets",
            b'[{"name": "a", "age": 1}, {"name": "b", "age": "x"}]',
            {
                "type": "int_parsing",
                "loc": ["body", 1, "age"],
                "msg": "Input should be a valid integer, unable to parse string as an integer",
                "input": "x",
            },
        ),
        (
            "/event",
            b"[1,]",
            {"type": "json_invalid", "loc": ["body"], "msg": _json_error("[1,]"), "input": "[1,]"},
        ),
        (
            "/event",
            b'{"kind": "k", "at": "x"}',
            {"type": "value_error", "loc": ["body", "at"], "msg": "Expected `int`, got `str`", "input": {"kind": "k", "at": "x"}},
        ),
        ("/event", b'{"at": 1}', {"type": "value_error", "loc": ["body"], "msg": "Object missing required field `kind`", "input": {"at": 1}}),
        (
            "/events",
            b'[{"kind": "k", "at": 1}, {"kind": 2, "at": 1}]',
            {
                "type": "value_error",
                "loc": ["body", "1", "kind"],
                "msg": "Expected `str`, got `int`",
                "input": [{"kind": "k", "at": 1}, {"kind": 2, "at": 1}],
            },
        ),
    ],
)
def test_body_validation_errors(path, body, error):
    router = Router()

    @router.post("/pet")
    def pet(p: Pet):
        return {}

    @router.post("/pets")
    def pets(p: list[Pet]):
        return {}

    @router.post("/event")
    def event(e: Event):
        return {}

    @router.post("/events")
    def events(e: list[Event]):
        return {}

    response = call(router, "POST", path, body=body)
    assert response.status == 422
    assert json.loads(response.body)["detail"] == [error]


def test_body_marker_and_other_bodies():
    router = Router()

    @router.post("/count")
    def count(n: Annotated[int, Body(description="how many")]) -> int:
        return n * 2

    @router.post("/upload")
    async def upload(file: UploadFile) -> str:
        return file.filename or ""

    @router.post("/raw")
    def raw(data: bytes) -> bytes:
        return data

    assert call(router, "POST", "/count", body=b"21").body == b"42"
    paths = document(router)["paths"]
    assert paths["/count"]["post"]["requestBody"]["description"] == "how many"
    assert paths["/upload"]["post"]["requestBody"]["content"]["multipart/form-data"]["schema"]["required"] == ["file"]
    assert paths["/upload"]["post"]["responses"]["200"]["content"] == {"text/plain": {"schema": {"type": "string"}}}
    assert "application/octet-stream" in paths["/raw"]["post"]["requestBody"]["content"]


def test_two_bodies_are_rejected():
    router = Router()

    @router.post("/two")
    def two(a: Pet, b: Pet):
        return {}

    with pytest.raises(TypeError, match="more than one way"):
        router.compile()


def test_security_from_middleware():
    class KeyAuth(Middleware):
        def openapi_security(self):
            return {"key": {"type": "apiKey", "in": "header", "name": "x-key"}}, [{"key": []}]

    class Scoped(Middleware):
        def openapi_security(self):
            return {"oauth": {"type": "oauth2", "flows": {}}}, [{"oauth": ["read"]}, {"key": []}]

    router = Router(middleware=[KeyAuth()])

    @router.get("/a")
    def a():
        return {}

    @router.get("/b", middleware=[Scoped()])
    def b():
        return {}

    schema = OpenAPI().schema(router)
    assert set(schema["components"]["securitySchemes"]) == {"key", "oauth"}
    assert schema["paths"]["/a"]["get"]["security"] == [{"key": []}]
    assert schema["paths"]["/b"]["get"]["security"] == [{"key": [], "oauth": ["read"]}, {"key": []}]


def test_served_pages():
    router = Router()

    @router.get("/pets")
    def pets():
        return []

    routes = router.compile()[0]
    served = OpenAPI(title="Pets", redoc_url=None).router(routes)
    assert json.loads(call(served, "GET", "/openapi.json").body)["paths"]["/pets"]["get"]["summary"] == "Pets"
    assert b"swagger-ui" in call(served, "GET", "/docs").body
    assert [r.pattern.template for r in served.compile()[0]] == ["/openapi.json", "/docs"]


def test_served_pages_behind_a_proxy():
    served = OpenAPI(servers=[{"url": "https://api.example"}]).router([])
    assert json.loads(call(served, "GET", "/openapi.json").body)["servers"] == [{"url": "https://api.example"}]
    document = json.loads(call(served, "GET", "/openapi.json", root_path="/proxy/").body)
    assert document["servers"] == [{"url": "/proxy"}, {"url": "https://api.example"}]
    assert b'url: "/proxy/openapi.json"' in call(served, "GET", "/docs", root_path="/proxy").body
    assert b'spec-url="/proxy/openapi.json"' in call(served, "GET", "/redoc", root_path="/proxy").body
    listed = OpenAPI(servers=[{"url": "/proxy"}]).router([])
    assert json.loads(call(listed, "GET", "/openapi.json", root_path="/proxy").body)["servers"] == [{"url": "/proxy"}]


def test_litestar_document():
    litestar = pytest.importorskip("litestar")
    from litestar.testing import TestClient

    router = Router()

    @router.post("/pets", status=201, tags=["pets"])
    def create_pet(pet: Pet) -> Pet:
        return pet

    @litestar.get("/native", sync_to_thread=False)
    def native() -> dict[str, str]:
        return {}

    other = Router()
    other.get("/other")(native.fn)
    app = other.apply(router.apply(litestar.Litestar([native])))
    with TestClient(app) as client:
        schema = client.get("/schema/openapi.json").json()
    validate(schema)
    assert set(schema["paths"]) == {"/native", "/pets", "/other"}
    assert schema["paths"]["/pets"]["post"]["requestBody"]["content"]["application/json"]["schema"] == {"$ref": "#/components/schemas/Pet"}
    assert {"Pet", "Size"} <= set(schema["components"]["schemas"])
    # the default OpenAPI config is shared, so another app must not see these routes
    with TestClient(litestar.Litestar([native])) as client:
        assert set(client.get("/schema/openapi.json").json()["paths"]) == {"/native"}
    without = router.apply(litestar.Litestar(openapi_config=None), openapi=OpenAPI(title="Pets"))
    with TestClient(without) as client:
        assert set(client.get("/openapi.json").json()["paths"]) == {"/pets"}


def test_plain_adapter_without_pydantic():
    assert _PlainAdapter(int).validate("3") == 3
    assert _PlainAdapter(bool).validate("off") is False
    assert _PlainAdapter(Size).validate("l") is Size.large
    assert _PlainAdapter(Size).schema({}) == {"enum": ["s", "l"]}
    assert _PlainAdapter(float).schema({}) == {"type": "number"}
    with pytest.raises(Exception, match="invalid int"):
        _PlainAdapter(int).validate("x")


def test_adapters_and_jsonable():
    assert isinstance(adapter_for(Event), type(adapter_for(Event)))
    assert jsonable(Pet(name="a", age=1)) == {"name": "a", "age": 1, "size": "s"}
    assert jsonable(Point(1, 2)) == {"x": 1, "y": 2}
    assert jsonable(Event("k", 1)) == {"kind": "k", "at": 1}
    assert jsonable(3) == 3
