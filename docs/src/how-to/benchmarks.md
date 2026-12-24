# Benchmarks

## How to run the benchmarks

The benchmarks live in `benchmarks/`, outside the test suite, and run from the repository root after installing the development extras (`make develop`).

To time the work baseroute does for each request inside one process, with no server or network:

```bash
make benchmark
```

This runs `benchmarks/test_hot_paths.py` with pytest-benchmark in a few seconds. Pass pytest-benchmark options to compare runs, for example `python -m pytest benchmarks/test_hot_paths.py --benchmark-autosave` on one branch and `python -m pytest benchmarks/test_hot_paths.py --benchmark-compare` on another.

To compare handlers written natively with the same handlers written with baseroute, over HTTP, on every framework:

```bash
make benchmark-http
```

Install [oha](https://github.com/hatoo/oha) first (`cargo install oha`, or your package manager) and make sure it is on `PATH`. Without it, the script falls back to an httpx2 client running in the same Python process, which is slower than most of the servers and hides most of the difference; the output says which load generator was used. A full run takes about seven minutes.

To limit the run or change the load, call the script directly:

```bash
python -m benchmarks.http --frameworks fastapi flask --duration 10 --concurrency 32
```

`--frameworks` takes any of `fastapi`, `starlette`, `flask`, `quart`, `tornado`, `robyn`, `falcon`, `falcon-asgi`, `aiohttp`, and `litestar` (default: all). `--duration` is seconds of load per endpoint (default 5), after a one-second warm-up, and `--concurrency` is the number of open connections (default 64). The script prints a Markdown table of requests per second and p50 and p99 latency for each endpoint. Before measuring, it checks that the native and baseroute apps return the same status and body for every endpoint, and it stops if any request under load gets an error or a status other than 200.

To check that baseroute stays within 10% of native on every framework, as CI does on each pull request:

```bash
make benchmark-check
```

This needs oha on `PATH` and skips every framework without it. For each framework it starts the native and baseroute servers side by side, alternates half-second loads between them for seven rounds per endpoint, and fails if the median overhead of any endpoint is over its limit. When an endpoint is over, the framework is measured again with new server processes and three times as many rounds, and it fails only if that endpoint's median over the rounds of both measurements is over its limit. Single rounds swing by 10 to 15% either way, so a median of a few rounds can land several points from the true overhead. On Linux, both servers run on the first CPU and oha on the others, so the servers do not compete with oha and both get the same CPU. Only one server is under load at a time. A limit other than 10% for an endpoint would be listed with its reason in `KNOWN` in `benchmarks/test_http_overhead.py`; there are none. A full run takes about six minutes. CI runs the check on Python 3.12; see [the WSGI cost on Python 3.11](../explanation.md#performance) for why. To change the 10% limit or the length of the run, set `BASEROUTE_OVERHEAD_LIMIT` (default 0.10), `BASEROUTE_OVERHEAD_ROUNDS` (default 7), or `BASEROUTE_OVERHEAD_DURATION` (seconds per load, default 0.5). To check some frameworks only, select them with `-k`:

```bash
python -m pytest -s benchmarks/test_http_overhead.py -k "fastapi or flask"
```

To add a framework, write a function in `benchmarks/http.py` that returns the native app when called with `native=True` and the framework's empty app with the baseroute router applied otherwise, then add a line for it to `FRAMEWORKS` with the function that serves it.
