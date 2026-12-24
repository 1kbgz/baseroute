"""Round-trip time of one request at a time, native handlers against baseroute handlers, on each framework.

Each case sends requests one after another over one keep-alive connection, so the time includes the client and the
network stack as well as the server. Only the servers of the framework being measured are running, and the native and
baseroute cases of each endpoint run one after the other, so drift on a shared machine hits both. Run with
`make benchmark`; `make benchmark-publish` compares baseroute with native.
"""

import http.client

import pytest

from .http import ENDPOINTS, FRAMEWORKS, _start, _stop

pytestmark = pytest.mark.full
# requests sent to each endpoint of a new server before it is measured, so no case pays for the server warming up
WARMUP = 500


def _request(connection: http.client.HTTPConnection, method: str, path: str, body: str | None) -> None:
    connection.request(method, path, body=body, headers={"content-type": "application/json"} if body else {})
    response = connection.getresponse()
    response.read()
    assert response.status == 200, response.status


@pytest.fixture(scope="module")
def servers():
    started: dict[tuple[str, str], tuple] = {}

    def port(framework: str, implementation: str) -> int:
        if (framework, implementation) not in started:
            for key in [key for key in started if key[0] != framework]:
                _stop(started.pop(key)[0])
            started[framework, implementation] = _start(framework, implementation)
            connection = http.client.HTTPConnection("127.0.0.1", started[framework, implementation][1])
            for method, path, body in ENDPOINTS.values():
                for _ in range(WARMUP):
                    _request(connection, method, path, body)
            connection.close()
        return started[framework, implementation][1]

    yield port
    for proc, _ in started.values():
        _stop(proc)


@pytest.mark.parametrize("implementation", ["native", "baseroute"])
@pytest.mark.parametrize("endpoint", list(ENDPOINTS))
@pytest.mark.parametrize("framework", list(FRAMEWORKS))
def test_round_trip(benchmark, servers, framework, implementation, endpoint):
    port = servers(framework, implementation)
    connection = http.client.HTTPConnection("127.0.0.1", port)
    try:
        benchmark(_request, connection, *ENDPOINTS[endpoint])
    finally:
        connection.close()
