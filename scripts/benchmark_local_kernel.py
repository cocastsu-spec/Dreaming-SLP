"""Measure the local Kernel and cold bridge without launching a provider or Orca."""
import argparse
import json
import math
import os
from pathlib import Path
import platform
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from dreaming_slp.kernel import Kernel
from dreaming_slp.store import Principal, Store, canonical

RUN = "benchmark-run"
STREAM = "run/" + RUN
PEERS = 20
READ = Principal("human", frozenset({"read@" + STREAM}))
SOURCE = Path(__file__).resolve().parent.parent


def summarize(ns):
    if not ns or any(type(value) is not int or value < 0 for value in ns):
        raise ValueError("Expected nonnegative nanoseconds")
    ordered = sorted(ns)
    return {"samples": len(ordered), "unit": "ms", "min": round(ordered[0]/1e6, 3),
            "p50": round(median(ordered)/1e6, 3),
            "p95": round(ordered[math.ceil(.95*len(ordered))-1]/1e6, 3) if len(ordered) >= 20 else None,
            "max": round(ordered[-1]/1e6, 3)}


def _cold_snapshot(data):
    body = {"schemaVersion": 1, "stream": STREAM, "operation": "OwnerSnapshot", "body": {"stopPreflight": True}}
    result = subprocess.run([sys.executable, "-B", "-E", "-s", "-X", "utf8", "-m", "dreaming_slp.bridge",
                             "--data", str(data), "--subject", "human", "--grant", "read@" + STREAM],
                            input=(canonical(body)+"\n").encode(), capture_output=True, cwd=SOURCE,
                            timeout=10, check=False)
    if result.returncode or not 0 < len(result.stdout) <= 128*1024:
        raise ValueError("Cold bridge failed")
    response = json.loads(result.stdout)
    if response.get("ok") is not True:
        raise ValueError("Cold bridge rejected snapshot")
    return response.get("result")


def benchmark(data, samples):
    if type(samples) is not int or not 1 <= samples <= 30 or not data.is_dir() or any(data.iterdir()):
        raise ValueError("Expected a private empty test directory and bounded sample count")
    store = Store(data / "dreaming-slp.sqlite")
    kernel = Kernel(store)
    version = 0

    def command(subject, operation, payload):
        nonlocal version
        actor = Principal(subject, frozenset({operation + "@" + STREAM}))
        result = kernel.command(actor, RUN, operation, {"key": f"bench-{version}", "version": version,
                                                       "generation": 1, "payload": payload})
        version += 1
        return result

    command("human", "CreateRun", {"lead": "lead", "supervisor": "supervisor", "objective": "Synthetic benchmark"})
    for i in range(PEERS):
        task = f"task-{i}"
        command("lead", "AddTask", {"taskId": task, "criteria": ["fixture"],
                                   "contract": {"goal": "fixture", "scope": "local", "output": "read"}})
        command("lead", "Assign", {"taskId": task, "peer": f"peer-{i}", "reviewer": "reviewer",
                                   "worktree": f"worktree-{i}"})
    before_burst = version
    append_ns = []
    for i in range(samples):
        start = perf_counter_ns()
        command("lead", "AddTask", {"taskId": f"extra-{i}", "criteria": ["fixture"],
                                   "contract": {"goal": "fixture", "scope": "local", "output": "read"}})
        append_ns.append(perf_counter_ns() - start)

    def snapshot():
        return store.snapshot(READ, STREAM, include_instance=True, owner_only=True)

    baseline = snapshot()
    peers = {task.get("peer") for task in baseline["state"]["tasks"].values() if task.get("peer")}
    if (len(peers) != PEERS or baseline["sequence"] != version or baseline["generation"] != 1):
        raise ValueError("Synthetic Peer state unconfirmed")
    reads, starts = [], []
    for _ in range(samples):
        start = perf_counter_ns()
        found = store.events(READ, STREAM, after=before_burst, limit=50, owner_only=True,
                             expected_instance=baseline["storeInstance"])
        reads.append(perf_counter_ns() - start)
        if [(row["sequence"], row["type"]) for row in found] != [
                (sequence, "AddTask") for sequence in range(before_burst+1, version+1)]:
            raise ValueError("Event gap")
        start = perf_counter_ns()
        view = _cold_snapshot(data)
        starts.append(perf_counter_ns() - start)
        if not isinstance(view, dict) or any(view.get(key) != baseline[key] for key in
                                            ("stream", "sequence", "generation", "storeInstance", "state")):
            raise ValueError("Cold bridge returned a different Run")
    if snapshot() != baseline:
        raise ValueError("Read mutated fixture")
    return {"classification": "LOCAL_KERNEL_BENCHMARK_ONLY", "assignedPeers": PEERS,
            "conditions": {"environment": sys.platform, "machine": platform.machine(),
                           "python": platform.python_version(), "logicalCpus": os.cpu_count()},
            "measurements": {"appendOneEvent": summarize(append_ns), "readEventPage": summarize(reads),
                             "coldBridgeSnapshot": summarize(starts)},
            "ui": "NOT_RUN", "provider": "NOT_RUN", "performanceAcceptance": "NOT_RUN"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, choices=range(1, 31), default=21, metavar="1..30")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="dslp-bench-") as temp:
        result = benchmark(Path(temp).resolve(), args.samples)
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
