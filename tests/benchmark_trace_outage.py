"""Measure the staged Python dispatcher fixture, not an installed UI or provider."""
import json
import math
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import tracemalloc

from scripts.stage_orca import stage


SAMPLES = 20
ROOT = Path(__file__).resolve().parents[1]


def measure(runtime):
    from dreaming_slp import dispatch
    from tests.test_dispatch import DispatcherTests

    expected = Path(runtime).resolve() / "dreaming_slp" / "dispatch.py"
    if Path(dispatch.__file__).resolve() != expected:
        raise RuntimeError("did not load staged dispatcher")

    def one():
        fixture = DispatcherTests()
        try:
            fixture.setUp()
            return fixture.exercise_exporter_outage()
        finally:
            fixture.doCleanups()

    one()  # Warm imports and SQLite; do not count this sample.
    timings = sorted(one() for _ in range(SAMPLES))
    tracemalloc.start()
    try:
        one()
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    return {
        "classification": "STAGED_DISPATCHER_EXPORTER_OUTAGE_FIXTURE_ONLY",
        "host": {"os":platform.system(), "arch":platform.machine(), "python":platform.python_version(),
                 "logicalCPUs":os.cpu_count()},
        "samples": SAMPLES,
        "scope": {"peers":20, "stopped":1, "unaffected":19, "bufferCapacity":8, "dropped":13},
        "stopIntentToReceiptMs": {
            "p50":round(timings[math.ceil(SAMPLES * .50)-1]/1e6, 3),
            "p95":round(timings[math.ceil(SAMPLES * .95)-1]/1e6, 3),
        },
        "pythonAllocatedPeakBytesSeparateTrial": peak,
        "orcaUI": "NOT_RUN",
        "installedAcceptance": "NOT_RUN",
        "provider": "NOT_RUN",
    }


def main():
    with TemporaryDirectory(prefix="slp-trace-outage-") as temp:
        root = Path(temp).resolve()
        data = root / "data"
        data.mkdir(mode=0o700)
        stage(root/"plugin", data, Path(sys.executable))
        # Prefer the staged module over the source copy and ignore user site/packages.
        runtime = str(root/"plugin"/"runtime")
        code = ("import sys,json; sys.path[:0]=sys.argv[1:3]; "
                "from tests.benchmark_trace_outage import measure; print(json.dumps(measure(sys.argv[1])))")
        reply = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", "-c", code, runtime, str(ROOT)],
                               cwd=data, capture_output=True, timeout=60, check=True)
        record = json.loads(reply.stdout)
        candidate = os.environ.get("GITHUB_SHA")
        if candidate is not None and not re.fullmatch(r"[a-f0-9]{40}", candidate):
            raise ValueError("invalid candidate revision")
        print(json.dumps({"candidate":candidate, **record}, sort_keys=True))


if __name__ == "__main__":
    main()
