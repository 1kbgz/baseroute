"""Check that baseroute handlers are at most 10% slower than native handlers on each framework, over HTTP.

Run with `make benchmark-check`; it needs oha on PATH. The native and baseroute servers run side by side and short loads
alternate between them, so drift on a shared machine hits both. Overhead is the median of several rounds. A framework
with an endpoint over its limit is measured again with new server processes and three times as many rounds, and fails
only if that endpoint's median over the rounds of both measurements is over its limit. Single rounds can swing by 10 to
15% either way, so a median of a few rounds can land several points from the true overhead. On Linux both servers run on the first CPU and oha on the others. Robyn passes each request
between two threads, and its speed depends on where the kernel puts them, so two Robyn servers sharing several CPUs could
measure 15 to 30% apart on every endpoint. On one CPU they get the same placement.

An endpoint can have another limit in KNOWN, with the reason next to it. BASEROUTE_OVERHEAD_LIMIT changes the 10% limit.
"""

import os
import shutil
import statistics

import pytest

from .http import ENDPOINTS, FRAMEWORKS, _oha, _start, _stop

LIMIT = float(os.environ.get("BASEROUTE_OVERHEAD_LIMIT", "0.10"))
# per framework and endpoint, a limit other than LIMIT, with the reason next to it
KNOWN: dict[str, dict[str, float]] = {}
ROUNDS = int(os.environ.get("BASEROUTE_OVERHEAD_ROUNDS", "7"))
DURATION = float(os.environ.get("BASEROUTE_OVERHEAD_DURATION", "0.5"))
CONCURRENCY = 64

OHA = shutil.which("oha") or ""
pytestmark = pytest.mark.skipif(not OHA, reason="oha is not on PATH")

# servers and oha inherit the CPUs of this process when they start
CPUS = sorted(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else []


def _rps(port: int, endpoint: str) -> float:
    method, path, body = ENDPOINTS[endpoint]
    return _oha(OHA, f"http://127.0.0.1:{port}{path}", method, body, DURATION, CONCURRENCY)[0]


def _measure(framework: str, rounds: int = ROUNDS) -> dict[str, list[float]]:
    """Return native req/s divided by baseroute req/s, minus one, for each round of each endpoint."""
    if len(CPUS) > 1:
        os.sched_setaffinity(0, CPUS[:1])
    servers = {variant: _start(framework, variant) for variant in ("native", "baseroute")}
    if len(CPUS) > 1:
        os.sched_setaffinity(0, CPUS[1:])
    try:
        ports = {variant: port for variant, (_, port) in servers.items()}
        for endpoint in ENDPOINTS:
            for port in ports.values():
                _rps(port, endpoint)
        samples: dict[str, list[float]] = {endpoint: [] for endpoint in ENDPOINTS}
        for i in range(rounds):
            for endpoint in ENDPOINTS:
                order = ("native", "baseroute") if i % 2 == 0 else ("baseroute", "native")
                rps = {variant: _rps(ports[variant], endpoint) for variant in order}
                samples[endpoint].append(rps["native"] / rps["baseroute"] - 1)
    finally:
        for proc, _ in servers.values():
            _stop(proc)
        if len(CPUS) > 1:
            os.sched_setaffinity(0, CPUS)
    for endpoint, xs in samples.items():
        print(f"\n{framework:12} {endpoint:20} median {statistics.median(xs):+6.1%}   rounds " + " ".join(f"{x:+.0%}" for x in xs), end="")
    return samples


def _over(samples: dict[str, list[float]], limits: dict[str, float]) -> dict[str, str]:
    medians = {endpoint: statistics.median(xs) for endpoint, xs in samples.items()}
    return {e: f"{e} {m:+.1%} (limit {limits[e]:.0%})" for e, m in medians.items() if m > limits[e]}


@pytest.mark.parametrize("framework", FRAMEWORKS)
def test_overhead(framework):
    limits = {endpoint: KNOWN.get(framework, {}).get(endpoint, LIMIT) for endpoint in ENDPOINTS}
    samples = _measure(framework)
    over = _over(samples, limits)
    if over:
        print(f"\n{framework}: {', '.join(over.values())}, measuring again", end="")
        again = _measure(framework, ROUNDS * 3)
        over = _over({e: samples[e] + again[e] for e in over}, limits)
    assert not over, f"{framework}: baseroute is slower than native by more than the limit: {', '.join(over.values())}"
