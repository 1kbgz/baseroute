"""Round-trip time of one request at a time, native handlers against baseroute handlers, on each framework.

Each case sends requests one after another over one keep-alive connection, so the time includes the client and the
network stack as well as the server. Run with `make benchmark`; `make benchmark-publish` compares baseroute with native.
"""

import http.client

import pytest

from .http import ENDPOINTS, FRAMEWORKS, _start, _stop

pytestmark = pytest.mark.full


@pytest.fixture(scope="module")
def servers():
    started: dict[tuple[str, str], tuple] = {}

    def port(framework: str, implementation: str) -> int:
        if (framework, implementation) not in started:
            started[framework, implementation] = _start(framework, implementation)
        return started[framework, implementation][1]

    yield port
    for proc, _ in started.values():
        _stop(proc)


@pytest.mark.parametrize("endpoint", list(ENDPOINTS))
@pytest.mark.parametrize("implementation", ["native", "baseroute"])
@pytest.mark.parametrize("framework", list(FRAMEWORKS))
def test_round_trip(benchmark, servers, framework, implementation, endpoint):
    port = servers(framework, implementation)
    method, path, body = ENDPOINTS[endpoint]
    headers = {"content-type": "application/json"} if body else {}
    connection = http.client.HTTPConnection("127.0.0.1", port)

    def request():
        connection.request(method, path, body=body, headers=headers)
        response = connection.getresponse()
        response.read()
        assert response.status == 200, response.status

    try:
        benchmark(request)
    finally:
        connection.close()
