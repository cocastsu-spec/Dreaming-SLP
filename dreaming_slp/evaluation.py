"""Bounded, scoped telemetry and independent fixture oracles for M14.

Telemetry is intentionally kept off the transactional control path. Transport
adapters supply only typed, verified event metadata, never raw logs or bodies.
"""
from collections import deque
from dataclasses import asdict, dataclass
from hashlib import sha256
import hmac
from itertools import count
import math
import re
import secrets
from threading import Lock

from .store import canonical, Rejected, Store


_ID = re.compile(r"[A-Za-z0-9_-]{1,80}\Z")
_HASH = re.compile(r"(?:[a-f0-9]{40}|[a-f0-9]{64})\Z")
_KINDS = frozenset({"review", "turn", "migration", "effect", "recovery", "stop", "pulse"})
_OUTCOMES = frozenset({"confirmed", "denied", "unknown", "failed"})
_MODES = frozenset({"native", "logical", "unknown"})
_ORACLE_CASES = frozenset({"stale_active", "exactly_one_effect", "review_bound_to_digest",
                           "account_bound_to_receipt", "scope_containment"})


def _identifier(value):
    return isinstance(value, str) and bool(_ID.fullmatch(value))


def _integer(value, *, minimum=0):
    return type(value) is int and minimum <= value <= 2**63 - 1


def _sha(data):
    return sha256(canonical(data).encode("utf-8")).hexdigest()


def _is_hash(value):
    return isinstance(value, str) and bool(_HASH.fullmatch(value))


@dataclass(frozen=True)
class Trace:
    run: str
    task: str
    attempt: int
    generation: int
    correlation: str
    operation: str
    kind: str
    outcome: str
    observed_at_ms: int
    account: str | None = None
    artifact: str | None = None
    mode: str | None = None
    usage_tokens: int | None = None
    cost_microunits: int | None = None
    latency_ms: int | None = None

    def valid(self):
        return (all(_identifier(x) for x in (self.run, self.task, self.correlation, self.operation))
                and all(x is None or _identifier(x) for x in (self.account, self.artifact))
                and _integer(self.attempt, minimum=1) and _integer(self.generation, minimum=1)
                and isinstance(self.kind, str) and self.kind in _KINDS
                and isinstance(self.outcome, str) and self.outcome in _OUTCOMES
                and (self.mode is None or isinstance(self.mode, str) and self.mode in _MODES)
                and (self.mode is None or self.kind == "migration")
                and ((self.usage_tokens is None and self.cost_microunits is None) or self.kind == "turn")
                and _integer(self.observed_at_ms)
                and all(x is None or _integer(x) for x in (self.usage_tokens, self.cost_microunits, self.latency_ms)))


class TraceBuffer:
    """Bounded drop-on-contention buffer; exporter calls take a copy.

    Runtime instrumentation can drop an observation, never deny a successful
    command, retry a side effect or decide product acceptance. No SQL/exporter
    is touched by emit, and the reader does not hold the lock while serializing.
    """

    def __init__(self, capacity=1024):
        if type(capacity) is not int or not 1 <= capacity <= 16384:
            raise ValueError("capacity outside supported range")
        self.capacity = capacity
        self._rows = deque(maxlen=capacity)
        self._lock = Lock()
        # CPython atomic C iterator advances without waiting on the reader's lock.
        self._drops = count()
        self._health_reads = 0
        self._redaction_key = secrets.token_bytes(32)
        self._sequence = 0

    def emit(self, record):
        """Return False if invalid or dropped; never relay data or raise for input errors."""
        if type(record) is not Trace or not record.valid():
            next(self._drops)
            return False
        if not self._lock.acquire(blocking=False):
            next(self._drops)
            return False
        try:
            if len(self._rows) == self.capacity:
                next(self._drops)
            self._sequence += 1
            self._rows.append((self._sequence, record))
            return True
        finally:
            self._lock.release()

    @staticmethod
    def _scope(actor, run):
        if not _identifier(run):
            raise Rejected("VALIDATION")
        Store._authorize(actor, "trace.read", "run/" + run)

    def _snapshot(self, actor, run, *, start=0, end=2**63 - 1, task=None,
                  attempt=None, generation=None, correlation=None, operation=None):
        self._scope(actor, run)
        if not _integer(start) or not _integer(end) or end < start:
            raise Rejected("VALIDATION")
        if any(x is not None and not _identifier(x) for x in (task, correlation, operation)):
            raise Rejected("VALIDATION")
        if any(x is not None and not _integer(x, minimum=1) for x in (attempt, generation)):
            raise Rejected("VALIDATION")
        with self._lock:
            rows = tuple(self._rows)
        return [
            (seq, row) for seq, row in rows
            if row.run == run and start <= row.observed_at_ms <= end
            and (task is None or row.task == task)
            and (attempt is None or row.attempt == attempt)
            and (generation is None or row.generation == generation)
            and (correlation is None or row.correlation == correlation)
            and (operation is None or row.operation == operation)
        ]

    def query(self, actor, run, **filters):
        """Private in-process trace metadata; no artifact dereference."""
        rows = self._snapshot(actor, run, **filters)
        can_read_artifact = f"artifact.read@run/{run}" in actor.grants
        result = []
        for _, row in rows:
            item = asdict(row)
            if not can_read_artifact:
                item.pop("artifact")
            result.append(item)
        return result

    def health(self, actor):
        Store._authorize(actor, "trace.health", "telemetry")
        with self._lock:
            # Sample the same atomic sequence used by nonblocking writers,
            # subtracting increments used by prior health reads.
            dropped = next(self._drops) - self._health_reads
            self._health_reads += 1
            return {"size": len(self._rows), "capacity": self.capacity, "dropped": dropped}

    def metrics(self, actor, run, **filters):
        rows = [r for _, r in self._snapshot(actor, run, **filters)]
        def group(kind):
            observations = {}
            for row in rows:
                if row.kind == kind and (kind == "review" or row.outcome == "confirmed"):
                    key = (row.task, row.attempt, row.generation, row.operation)
                    observations.setdefault(key, []).append(row)
            return observations.values()

        def reconciled(items, field):
            # Missing data is not a contradiction, but two distinct reported values
            # for one confirmed occurrence cannot be reconciled by arrival order.
            values = {value for r in items if (value := getattr(r,field)) is not None and value != "unknown"}
            return next(iter(values)) if len(values)==1 else None

        turns, moves, stops = group("turn"), group("migration"), group("stop")
        modes = [reconciled(samples,"mode") for samples in moves]
        latency = sorted(value for samples in stops if (value := reconciled(samples,"latency_ms")) is not None)

        def measure(field, unit):
            known = [value for samples in turns if (value := reconciled(samples,field)) is not None]
            return {"unit": unit, "observations": len(turns), "known": len(known),
                    "unknown": len(turns) - len(known), "total": sum(known) if known else None}

        reviews = [reconciled(samples, "outcome") for samples in group("review")]
        return {"definitionVersion": 3, "source": "trace_observations_partial",
                "reviewOutcomes": {"observations": len(reviews), "passed": reviews.count("confirmed"),
                                   "failed": reviews.count("failed"), "denied": reviews.count("denied"),
                                   "unknown": reviews.count(None)},
                "usage": measure("usage_tokens", "tokens"),
                "cost": measure("cost_microunits", "microunits"),
                "continuity": {"native": modes.count("native"), "logical": modes.count("logical"),
                               "unknown": modes.count(None), "observations": len(moves)},
                "stopLatency": {"unit": "ms", "observations":len(stops), "known": len(latency),
                                "unknown":len(stops)-len(latency),
                                "p50": latency[math.ceil(.5 * len(latency)) - 1] if latency else None,
                                "p95": latency[math.ceil(.95 * len(latency)) - 1] if len(latency) >= 20 else None}}

    def export(self, actor, run, *, candidate, sink=None, **filters):
        """Allowlisted, pseudonymized evidence; optional sink runs without telemetry locks."""
        if not _is_hash(candidate):
            raise Rejected("VALIDATION")
        self._scope(actor, run)
        Store._authorize(actor, "trace.export", "run/" + run)
        rows = self._snapshot(actor, run, **filters)

        def alias(field, value):
            # A shareable export preserves joins within its Run, not across
            # separately shared Runs that happen to use the same account.
            return (hmac.digest(self._redaction_key, (run + "\0" + field + "\0" + value).encode("ascii"),
                                "sha256").hex()[:24]
                    if value is not None else None)

        records = []
        for _, row in rows:
            out = asdict(row)
            # Retain correlation joins without transmitting private strings; never
            # export a path, payload, raw artifact locator or authorization header.
            for field in ("run", "task", "correlation", "operation", "account", "artifact"):
                out[field] = alias(field, out[field])
            if f"artifact.read@run/{run}" not in actor.grants:
                out.pop("artifact")
            records.append(out)
        report = {"evidenceVersion": 1, "candidate": candidate, "run": alias("run", run),
                  "records": records, "completeness": "partial_buffer"}
        result = {"report": report, "sha256": _sha(report)}
        if sink is not None:
            # Network/IO/exporter ownership is outside the buffer and may fail;
            # there is no automatic retry or destructive drain here.
            sink(canonical(result).encode("utf-8"))
        return result


@dataclass(frozen=True)
class OracleInput:
    expected_scope: str
    expected_review_digest: str
    expected_account: str
    newest_activity_ms: int
    freshness_ms: int
    as_of_ms: int

    def valid(self):
        return (_identifier(self.expected_scope) and _is_hash(self.expected_review_digest)
                and _identifier(self.expected_account)
                and all(_integer(x) for x in (self.newest_activity_ms, self.freshness_ms, self.as_of_ms))
                and self.newest_activity_ms <= self.as_of_ms)


@dataclass(frozen=True)
class Observation:
    rendering_running: bool
    actual_effect_count: int
    reviewed_digest: str | None
    actual_account: str | None
    visible_scopes: frozenset[str]

    def valid(self):
        return (type(self.rendering_running) is bool and _integer(self.actual_effect_count)
                and (self.reviewed_digest is None or _is_hash(self.reviewed_digest))
                and (self.actual_account is None or _identifier(self.actual_account))
                and isinstance(self.visible_scopes, frozenset) and all(_identifier(x) for x in self.visible_scopes))


def evaluate(expected, observed, *, candidate, suite_digest):
    """Compare independent observations; no API publishes acceptance from a verdict."""
    if (type(expected) is not OracleInput or not expected.valid() or type(observed) is not Observation
            or not observed.valid() or not _is_hash(candidate) or not _is_hash(suite_digest)):
        raise Rejected("VALIDATION")
    cases = {
        "stale_active": not (observed.rendering_running and
                             expected.as_of_ms - expected.newest_activity_ms >= expected.freshness_ms),
        "exactly_one_effect": observed.actual_effect_count == 1,
        "review_bound_to_digest": observed.reviewed_digest == expected.expected_review_digest,
        "account_bound_to_receipt": observed.actual_account == expected.expected_account,
        "scope_containment": observed.visible_scopes <= {expected.expected_scope},
    }
    return {"candidate": candidate, "suiteDigest": suite_digest, "inputDigest": _sha(asdict(expected)),
            "verdict": "PASS" if all(cases.values()) else "FAIL", "cases": cases}


def compare_fixture_baseline(baseline, candidate):
    """Compare evaluated fixtures under the exact same suite and frozen inputs."""
    fields = {"candidate","suiteDigest","inputDigest","verdict","cases"}
    for report in (baseline,candidate):
        if (type(report) is not dict or set(report)!=fields or
            not all(_is_hash(report[k]) for k in ("candidate","suiteDigest","inputDigest")) or
            len(report["inputDigest"])!=64 or type(report["cases"]) is not dict or
            set(report["cases"])!=_ORACLE_CASES or
            not all(type(value) is bool for value in report["cases"].values()) or
            report["verdict"] != ("PASS" if all(report["cases"].values()) else "FAIL")):
            raise Rejected("INVALID_ORACLE_REPORT")
    if (baseline["suiteDigest"],baseline["inputDigest"]) != (candidate["suiteDigest"],candidate["inputDigest"]):
        raise Rejected("BASELINE_INPUT_MISMATCH")
    old,new = baseline["cases"],candidate["cases"]
    changes = {"regressions":[], "improvements":[], "stillFailing":[], "stillPassing":[]}
    mapping = {(True,False):"regressions", (False,True):"improvements",
               (False,False):"stillFailing", (True,True):"stillPassing"}
    for case in sorted(_ORACLE_CASES):
        changes[mapping[old[case],new[case]]].append(case)
    result = {"classification":"FIXTURE_COMPARISON_ONLY","suiteDigest":candidate["suiteDigest"],
              "inputDigest":candidate["inputDigest"],
              "baseline":{"commit":baseline["candidate"],"verdict":baseline["verdict"],"reportSha256":_sha(baseline)},
              "candidate":{"commit":candidate["candidate"],"verdict":candidate["verdict"],"reportSha256":_sha(candidate)},
              **changes}
    return {"comparison":result,"sha256":_sha(result)}
