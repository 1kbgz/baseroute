import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from baseroute import Request, Router


def build() -> Router:
    api = Router(prefix="/api")

    @api.get("/users/{id:int}/files/{rest:path}", name="user-file")
    def user_file(id: int, rest: str):
        return {"id": id, "rest": rest}

    @api.get("/search")
    def search():
        return {"search": True}

    v1 = Router(prefix="/v1")

    @v1.get("/items/{slug}")
    def item(slug: str):
        return {"slug": slug}

    api.include(v1, prefix="/shop")
    return api


def test_paths_with_prefixes_and_encoding():
    api = build()
    assert api.url_path_for("user-file", id=3, rest="a b/c.txt") == "/api/users/3/files/a%20b/c.txt"
    # a route without a name option is named after its handler
    assert api.url_path_for("search") == "/api/search"
    assert api.url_path_for("item", slug="y z&ü") == "/api/shop/v1/items/y%20z%26%C3%BC"


def test_built_paths_route_back_to_their_handlers():
    api = build()
    client = TestClient(api.apply(Starlette()))
    assert client.get(api.url_path_for("user-file", id=3, rest="a b/c.txt")).json() == {"id": 3, "rest": "a b/c.txt"}
    assert client.get(api.url_path_for("search")).json() == {"search": True}
    assert client.get(api.url_path_for("item", slug="y z&ü")).json() == {"slug": "y z&ü"}


def test_names_follow_the_last_compile():
    api = build()
    api.compile()

    @api.get("/late")
    def late():
        return {"late": True}

    # the router is lazy: a route added after compile is known after the next one
    with pytest.raises(KeyError):
        api.url_path_for("late")
    client = TestClient(api.apply(Starlette()))
    assert client.get(api.url_path_for("late")).json() == {"late": True}


@pytest.mark.parametrize(
    ("name", "params", "error"),
    [
        ("nope", {}, KeyError),
        ("user-file", {"id": 1}, ValueError),
        ("user-file", {"id": 1, "rest": "r", "extra": 2}, ValueError),
        ("user-file", {"id": "x", "rest": "r"}, ValueError),
        # a slash in a value would not route back to the handler, so only path parameters take one
        ("item", {"slug": "a/b"}, ValueError),
    ],
)
def test_invalid_names_and_parameters(name, params, error):
    with pytest.raises(error):
        build().url_path_for(name, **params)


def test_absolute_url_from_a_request():
    request = Request("GET", "https://example.com:8443/anything", root_path="/proxy")
    assert build().url_for(request, "user-file", id=1, rest="r") == "https://example.com:8443/proxy/api/users/1/files/r"
