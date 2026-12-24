# Benchmark results

These numbers come from one laptop and are only useful relative to each other. Server and client ran on the same machine, so absolute times and requests per second are slower than on a server. [About baseroute](../explanation.md#performance) explains where the time goes.

The same runs are published as interactive reports: [all benchmarks](https://1kbgz.github.io/baseroute/benchmarks/), with a chart for each across recorded versions, and [baseroute against native](https://1kbgz.github.io/baseroute/benchmarks/comparison/), with the ratio for each framework and endpoint.

## Machine and versions

- Machine: Intel Core i7-1360P (12 cores, 16 threads), Linux 6.8, Python 3.12.3
- Versions: baseroute 0.1.1 (commit 4dc67f5), FastAPI 0.168.3, Starlette 1.11.2, Flask 3.1.3, Werkzeug 3.1.9, Quart 0.22.0, Tornado 6.6.2, Robyn 0.88.0, Falcon 4.4.0, aiohttp 3.14.5, Litestar 2.25.0, pydantic 2.14.4, msgspec 0.23.0, uvicorn 0.58.0 with uvloop 0.22.1, gunicorn 27.0.1, xorjson 4.0.0, oha 1.17.0
- Servers: uvicorn for FastAPI, Starlette, Quart, Falcon ASGI, and Litestar; gunicorn with one sync worker for Flask and Falcon WSGI; Tornado's, Robyn's, and aiohttp's own servers, one process each

## Endpoints

Both HTTP benchmarks serve the same four endpoints from each framework, once with handlers written with the framework's own tools and pydantic (native) and once with baseroute:

- `GET /plain` returns a small JSON object.
- `GET /items/42?q=blue` reads an `int` path parameter and a query parameter.
- `POST /items` validates a two-field pydantic model from the JSON body.
- `GET /large` returns 100 items of five fields each, about 10 KB of JSON.

## Time per step in process

Medians of the work baseroute does for each request, in microseconds, timed inside one process with no server or network. The full dispatch rows exclude the adapter's conversion to and from the framework's types, and run without an event loop, since none of these coroutines suspend.

| Step                                                       | Time (µs) |
| ---------------------------------------------------------- | --------: |
| `PathPattern.convert`, one `int` and one `uuid` parameter  |       1.3 |
| `Request(...)` with five headers and a JSON body           |       0.9 |
| `Signature.bind`, path, query, and pydantic body parameter |       2.6 |
| `Signature.bind`, path, query, and msgspec body parameter  |       1.7 |
| `Item.model_validate_json` alone, for comparison           |       0.8 |
| `to_response` for a four-key dict                          |       0.8 |
| Full dispatch, no parameters                               |       2.2 |
| Full dispatch, path, query, and pydantic body parameter    |       5.2 |

## Round-trip time

The fastest round trip, in microseconds, of one request at a time over one keep-alive connection, out of thousands per endpoint. The time includes the client and the network stack as well as the server. The fastest round trip is used because other processes on the machine slow down some requests at random, which moves medians by up to tens of percent between runs while the fastest round trip moves by about 2%. Robyn's rows move by up to 20 points between runs, because its speed depends on where the kernel puts its two threads. A negative difference means baseroute was faster.

| Framework   | Endpoint           | Native (µs) | baseroute (µs) | Difference |
| ----------- | ------------------ | ----------: | -------------: | ---------: |
| fastapi     | GET /plain         |         179 |            144 |       -20% |
| fastapi     | GET /items/\{id}?q |         207 |            148 |       -29% |
| fastapi     | POST /items        |         250 |            185 |       -26% |
| fastapi     | GET /large         |        1023 |            167 |       -84% |
| starlette   | GET /plain         |         134 |            133 |        -1% |
| starlette   | GET /items/\{id}?q |         142 |            136 |        -4% |
| starlette   | POST /items        |         173 |            173 |        -0% |
| starlette   | GET /large         |         221 |            150 |       -32% |
| flask       | GET /plain         |         219 |            224 |        +2% |
| flask       | GET /items/\{id}?q |         238 |            238 |        -0% |
| flask       | POST /items        |         257 |            255 |        -1% |
| flask       | GET /large         |         329 |            239 |       -27% |
| quart       | GET /plain         |         233 |            226 |        -3% |
| quart       | GET /items/\{id}?q |         248 |            238 |        -4% |
| quart       | POST /items        |         279 |            272 |        -3% |
| quart       | GET /large         |         353 |            246 |       -31% |
| tornado     | GET /plain         |         140 |            141 |        +1% |
| tornado     | GET /items/\{id}?q |         154 |            153 |        -1% |
| tornado     | POST /items        |         176 |            184 |        +5% |
| tornado     | GET /large         |         229 |            157 |       -31% |
| robyn       | GET /plain         |          81 |             83 |        +3% |
| robyn       | GET /items/\{id}?q |          83 |            104 |       +25% |
| robyn       | POST /items        |          93 |             99 |        +6% |
| robyn       | GET /large         |         102 |             98 |        -4% |
| falcon      | GET /plain         |         152 |            156 |        +3% |
| falcon      | GET /items/\{id}?q |         155 |            162 |        +4% |
| falcon      | POST /items        |         172 |            179 |        +5% |
| falcon      | GET /large         |         240 |            174 |       -27% |
| falcon-asgi | GET /plain         |         132 |            131 |        -1% |
| falcon-asgi | GET /items/\{id}?q |         136 |            137 |        +1% |
| falcon-asgi | POST /items        |         166 |            169 |        +2% |
| falcon-asgi | GET /large         |         220 |            148 |       -33% |
| aiohttp     | GET /plain         |          75 |             74 |        -2% |
| aiohttp     | GET /items/\{id}?q |          79 |             79 |        +0% |
| aiohttp     | POST /items        |          96 |             95 |        -1% |
| aiohttp     | GET /large         |         148 |             88 |       -40% |
| litestar    | GET /plain         |         150 |            143 |        -5% |
| litestar    | GET /items/\{id}?q |         157 |            146 |        -7% |
| litestar    | POST /items        |         210 |            191 |        -9% |
| litestar    | GET /large         |         170 |            158 |        -7% |

## Throughput under load

Requests per second and latency with 64 connections, from 5 seconds of load per endpoint after a 1 second warm-up, generated by oha. Overhead is native requests per second divided by baseroute requests per second, minus one: the extra time per request when the server is saturated. A negative value means baseroute was faster. Robyn's rows vary by 10 to 40 points between runs for the reason given above.

| Framework   | Endpoint           | Native req/s | baseroute req/s | Overhead | p50 ms (native / baseroute) | p99 ms (native / baseroute) |
| ----------- | ------------------ | -----------: | --------------: | -------: | --------------------------: | --------------------------: |
| fastapi     | GET /plain         |        7,279 |           9,797 |     -26% |                 8.62 / 6.81 |               15.85 / 11.39 |
| fastapi     | GET /items/\{id}?q |        6,109 |           9,405 |     -35% |                11.10 / 6.68 |               17.82 / 11.94 |
| fastapi     | POST /items        |        5,518 |           7,957 |     -31% |                11.98 / 7.50 |               18.65 / 14.30 |
| fastapi     | GET /large         |        1,121 |           8,561 |     -87% |                50.30 / 6.70 |              103.31 / 13.82 |
| starlette   | GET /plain         |       10,977 |          11,016 |      -0% |                 5.36 / 5.66 |               10.47 / 10.45 |
| starlette   | GET /items/\{id}?q |       10,124 |          10,331 |      -2% |                 6.34 / 6.11 |               10.71 / 11.00 |
| starlette   | POST /items        |        8,843 |           8,667 |      +2% |                 7.37 / 7.69 |               11.67 / 12.52 |
| starlette   | GET /large         |        5,551 |           9,087 |     -39% |                10.71 / 6.61 |               21.64 / 13.43 |
| flask       | GET /plain         |        4,547 |           4,846 |      -6% |               13.61 / 13.04 |               24.57 / 16.66 |
| flask       | GET /items/\{id}?q |        4,473 |           4,254 |      +5% |               14.11 / 14.55 |               16.55 / 24.26 |
| flask       | POST /items        |        4,164 |           3,755 |     +11% |               15.25 / 16.65 |               19.10 / 24.59 |
| flask       | GET /large         |        3,048 |           3,983 |     -23% |               20.61 / 15.65 |               28.22 / 22.64 |
| quart       | GET /plain         |        5,215 |           5,362 |      -3% |               12.12 / 11.73 |               24.47 / 25.07 |
| quart       | GET /items/\{id}?q |        4,819 |           5,062 |      -5% |               12.97 / 12.41 |               25.65 / 26.47 |
| quart       | POST /items        |        4,439 |           4,651 |      -5% |               14.24 / 13.80 |               27.33 / 29.09 |
| quart       | GET /large         |        3,307 |           4,863 |     -32% |               19.04 / 12.91 |               31.94 / 28.46 |
| tornado     | GET /plain         |        7,619 |           8,354 |      -9% |                 8.31 / 7.57 |                 9.72 / 9.43 |
| tornado     | GET /items/\{id}?q |        7,095 |           7,373 |      -4% |                 8.93 / 8.58 |               10.89 / 10.02 |
| tornado     | POST /items        |        6,981 |           7,533 |      -7% |                 9.09 / 8.38 |                9.80 / 11.27 |
| tornado     | GET /large         |        4,662 |           7,403 |     -37% |                13.64 / 8.50 |               14.84 / 14.37 |
| robyn       | GET /plain         |       22,139 |          19,028 |     +16% |                 2.64 / 2.82 |                 5.35 / 7.31 |
| robyn       | GET /items/\{id}?q |       21,572 |          18,992 |     +14% |                 2.73 / 2.97 |                 5.37 / 6.50 |
| robyn       | POST /items        |       19,584 |          19,473 |      +1% |                 2.86 / 3.01 |                 6.66 / 6.15 |
| robyn       | GET /large         |       15,919 |          15,475 |      +3% |                 3.54 / 3.70 |                 7.92 / 8.06 |
| falcon      | GET /plain         |        8,135 |           6,999 |     +16% |                 7.64 / 8.45 |               13.22 / 18.33 |
| falcon      | GET /items/\{id}?q |        8,150 |           7,461 |      +9% |                 7.57 / 8.31 |               12.72 / 13.99 |
| falcon      | POST /items        |        6,627 |           6,494 |      +2% |                 9.32 / 9.46 |               15.48 / 17.89 |
| falcon      | GET /large         |        4,161 |           7,066 |     -41% |                15.00 / 8.66 |               25.65 / 14.65 |
| falcon-asgi | GET /plain         |       11,130 |          11,405 |      -2% |                 5.72 / 5.60 |                10.06 / 9.51 |
| falcon-asgi | GET /items/\{id}?q |       10,697 |          10,818 |      -1% |                 5.79 / 5.98 |                11.12 / 9.42 |
| falcon-asgi | POST /items        |        9,100 |           9,059 |      +0% |                 7.24 / 6.77 |               12.51 / 12.66 |
| falcon-asgi | GET /large         |        5,648 |           9,722 |     -42% |                10.04 / 6.02 |               21.00 / 12.29 |
| aiohttp     | GET /plain         |       33,592 |          35,222 |      -5% |                 1.90 / 1.78 |                 2.07 / 2.54 |
| aiohttp     | GET /items/\{id}?q |       29,433 |          29,497 |      -0% |                 2.13 / 2.15 |                 2.95 / 2.49 |
| aiohttp     | POST /items        |       22,985 |          23,673 |      -3% |                 2.75 / 2.66 |                 3.26 / 3.22 |
| aiohttp     | GET /large         |        9,196 |          24,004 |     -62% |                 6.81 / 2.63 |                11.59 / 3.40 |
| litestar    | GET /plain         |        9,213 |          10,241 |     -10% |                 6.66 / 6.12 |               12.88 / 11.00 |
| litestar    | GET /items/\{id}?q |        8,511 |           9,819 |     -13% |                 7.91 / 6.52 |               13.41 / 11.33 |
| litestar    | POST /items        |        6,822 |           7,703 |     -11% |                 9.64 / 8.85 |               17.11 / 13.98 |
| litestar    | GET /large         |        7,643 |           8,860 |     -14% |                 7.45 / 6.34 |               16.07 / 12.92 |
