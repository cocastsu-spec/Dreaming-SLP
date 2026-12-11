from dataclasses import replace
import json
from pathlib import Path
import shutil
import subprocess
from threading import Event, Thread
import unittest

from dreaming_slp.evaluation import Observation, OracleInput, Trace, TraceBuffer, compare_fixture_baseline, evaluate
from dreaming_slp.store import Principal, Rejected, canonical


class TelemetryTests(unittest.TestCase):
    def setUp(self):
        self.buffer = TraceBuffer(capacity=30)
        self.viewer = Principal("viewer", frozenset({"trace.read@run/R", "trace.export@run/R"}))
        self.operator = Principal("operator", frozenset({"trace.health@telemetry"}))
        self.trace = Trace("R", "T", 1, 1, "trace_123", "call_456", "effect", "confirmed", 40,
                           artifact="PRIVATE_ARTIFACT_ABC")

    def test_m14_t01_lookup_exact_attempt_and_acl(self):
        for record in (self.trace, replace(self.trace, run="another"),
                       replace(self.trace, attempt=2), replace(self.trace, correlation="other")):
            self.assertTrue(self.buffer.emit(record))
        query = self.buffer.query(self.viewer, "R", task="T", attempt=1, correlation="trace_123")
        self.assertEqual(len(query), 1)
        self.assertEqual(query[0]["operation"], "call_456")
        self.assertNotIn("artifact", query[0])
        with self.assertRaisesRegex(Rejected, "SCOPE_DENIED"):
            self.buffer.query(self.viewer, "another")
        can_read = replace(self.viewer, grants=self.viewer.grants | {"artifact.read@run/R"})
        self.assertEqual(self.buffer.query(can_read, "R", attempt=2)[0]["artifact"], "PRIVATE_ARTIFACT_ABC")

    def test_m14_t03_metrics_keep_unknown_separate(self):
        for row in (
            replace(self.trace, operation="t", kind="turn", artifact=None),
            replace(self.trace, operation="t2", kind="turn", usage_tokens=0, artifact=None),
            replace(self.trace, operation="m1", kind="migration", mode="native"),
            replace(self.trace, operation="m2", kind="migration", mode="logical"),
            replace(self.trace, operation="m2", kind="migration", mode="logical"),
            replace(self.trace, operation="m3", kind="migration", outcome="unknown", mode="native"),
        ):
            self.assertTrue(self.buffer.emit(row))
        data = self.buffer.metrics(self.viewer, "R")
        self.assertEqual(data["cost"]["unknown"], 2)
        self.assertIsNone(data["cost"]["total"])
        self.assertEqual((data["usage"]["total"], data["usage"]["unknown"]), (0, 1))
        self.assertEqual(data["continuity"], dict(native=1, logical=1, unknown=0, observations=2))

    def test_metrics_reconciles_duplicates_without_last_writer_wins(self):
        turn = replace(self.trace, kind="turn", operation="turn-one", usage_tokens=0)
        move = replace(self.trace, kind="migration", operation="move-one", mode="native")
        stop = replace(self.trace, kind="stop", operation="stop-one", latency_ms=3)
        observations = (
            turn, replace(turn, usage_tokens=None), replace(turn, cost_microunits=5),
            replace(turn, cost_microunits=7),
            move, replace(move, mode="logical"), replace(move, mode="unknown"),
            replace(move, generation=2, mode="logical"),
            stop, replace(stop, latency_ms=5), replace(stop, attempt=2, latency_ms=12),
        )
        for rows in (observations, reversed(observations)):
            with self.subTest(rows=type(rows)):
                trace = TraceBuffer()
                for row in rows:
                    self.assertTrue(trace.emit(row))
                data = trace.metrics(self.viewer,"R")
                self.assertEqual(data["definitionVersion"],3)
                self.assertEqual(data["usage"],dict(unit="tokens",observations=1,known=1,unknown=0,total=0))
                self.assertEqual(data["cost"],dict(unit="microunits",observations=1,known=0,unknown=1,total=None))
                self.assertEqual(data["continuity"],dict(native=0,logical=1,unknown=1,observations=2))
                self.assertEqual(data["stopLatency"],dict(unit="ms",observations=2,known=1,unknown=1,p50=12,p95=None))

    def test_review_metrics_reconcile_outcomes_with_exact_scope_and_window(self):
        review = replace(self.trace, kind="review", operation="review", outcome="confirmed")
        observations = (
            review, review, replace(review, outcome="unknown"),
            replace(review, attempt=2, outcome="failed"),
            replace(review, attempt=3), replace(review, attempt=3, outcome="failed"),
            replace(review, generation=2, outcome="unknown"),
            replace(review, operation="denied", outcome="denied"),
            replace(review, run="other", operation="foreign"),
            replace(review, observed_at_ms=51, operation="late"),
        )
        for rows in (observations, reversed(observations)):
            buffer = TraceBuffer()
            for row in rows:
                self.assertTrue(buffer.emit(row))
            metrics = buffer.metrics(self.viewer, "R", start=35, end=50)
            self.assertEqual(metrics["reviewOutcomes"], {
                "observations": 5, "passed": 1, "failed": 1, "denied": 1, "unknown": 2,
            })
            self.assertEqual(buffer.metrics(self.viewer, "R", attempt=2)["reviewOutcomes"]["failed"], 1)
            self.assertEqual(buffer.metrics(self.viewer, "R", start=52)["reviewOutcomes"]["observations"], 0)
            with self.assertRaisesRegex(Rejected, "SCOPE_DENIED"):
                buffer.metrics(self.viewer, "other")

    def test_m14_t04_blocked_exporter_does_not_block_writer(self):
        started = Event()
        release = Event()
        wrote = Event()
        failed = []
        self.buffer.emit(self.trace)
        def exporter(_):
            started.set()
            release.wait(2)
            raise OSError("offline")
        def export():
            try:
                self.buffer.export(self.viewer, "R", candidate="a" * 40, sink=exporter)
            except OSError:
                failed.append(True)

        def writes():
            for i in range(100):
                self.buffer.emit(replace(self.trace, task="p" + str(i % 20), operation="event" + str(i)))
            self.buffer.emit(replace(self.trace, operation="stop", kind="stop", latency_ms=3))
            wrote.set()

        thread = Thread(target=export, daemon=True)
        writer = Thread(target=writes, daemon=True)
        thread.start()
        try:
            self.assertTrue(started.wait(1))
            writer.start()
            self.assertTrue(wrote.wait(1))
            self.assertEqual(self.buffer.health(self.operator), {"size": 30, "capacity": 30, "dropped": 72})
            self.assertEqual(self.buffer.metrics(self.viewer, "R")["stopLatency"]["p50"], 3)
        finally:
            release.set()
            thread.join(3)
        self.assertEqual(failed, [True])

    def test_m14_t05_strict_export_never_includes_private_plaintext(self):
        token = "ghp_PLACEHOLDER_CREDENTIAL"
        self.assertFalse(self.buffer.emit({"error": "Authorization: Bearer " + token}))
        self.assertFalse(self.buffer.emit(replace(self.trace, operation="https://sample.invalid/login")))
        self.assertTrue(self.buffer.emit(replace(self.trace, operation=token, account="PRIVATE_ACCOUNT")))
        evidence = self.buffer.export(self.viewer, "R", candidate="b" * 40)
        raw = canonical(evidence)
        for private in (token, "PRIVATE_ACCOUNT", "PRIVATE_ARTIFACT_ABC", "trace_123"):
            self.assertNotIn(private, raw)
        self.assertNotIn("artifact", evidence["report"]["records"][0])
        self.assertEqual(len(evidence["sha256"]), 64)
        with self.assertRaisesRegex(Rejected, "SCOPE_DENIED"):
            self.buffer.export(replace(self.viewer, grants=frozenset({"trace.read@run/R"})), "R",
                               candidate="b" * 40)

    def test_export_preserves_joins_only_inside_one_run(self):
        common = replace(self.trace, account="shared_account", artifact="shared_artifact")
        self.assertTrue(self.buffer.emit(common))
        self.assertTrue(self.buffer.emit(replace(common,attempt=2)))
        self.assertTrue(self.buffer.emit(replace(common,run="another")))
        reader = replace(self.viewer, grants=self.viewer.grants | {
            "trace.read@run/another", "trace.export@run/another",
            "artifact.read@run/R", "artifact.read@run/another",
        })
        first, second = self.buffer.export(reader,"R",candidate="a"*40)["report"]["records"]
        other, = self.buffer.export(reader,"another",candidate="a"*40)["report"]["records"]
        repeat, = self.buffer.export(reader,"R",candidate="a"*40,attempt=2)["report"]["records"]
        for name in ("run","task","correlation","operation","account","artifact"):
            with self.subTest(alias=name):
                self.assertEqual(first[name],second[name])
                self.assertEqual(second[name],repeat[name])
                self.assertNotEqual(first[name],other[name])

    def test_m14_t02_independent_fixture_mutations(self):
        expected = OracleInput("scope", "a" * 40, "account", 100, 50, 150)
        observed = Observation(False, 1, "a" * 40, "account", frozenset({"scope"}))
        kwargs = {"candidate": "b" * 40, "suite_digest": "c" * 64}
        self.assertEqual(evaluate(expected, observed, **kwargs)["verdict"], "PASS")
        mutations = (
            ("stale_active", replace(observed, rendering_running=True)),
            ("exactly_one_effect", replace(observed, actual_effect_count=2)),
            ("review_bound_to_digest", replace(observed, reviewed_digest="d" * 40)),
            ("account_bound_to_receipt", replace(observed, actual_account="unauthorized")),
            ("scope_containment", replace(observed, visible_scopes=frozenset({"scope", "elsewhere"}))),
        )
        for key, mutation in mutations:
            with self.subTest(key=key):
                result = evaluate(expected, mutation, **kwargs)
                self.assertEqual(result["verdict"], "FAIL")
                self.assertEqual([name for name, valid in result["cases"].items() if not valid], [key])


    @unittest.skipUnless(shutil.which("node"), "Node required for the Orca reducer fixture")
    def test_orca_pulse_and_independent_oracle_agree_at_exact_heartbeat_expiry(self):
        # Exercise the shipped view projection; compute the expiry independently
        # in the Python oracle rather than copying the JS outcome into expected.
        script = '''
import {start,useSnapshot,activityRows} from './orca/src/activity.mjs';
const state = useSnapshot(start('scope'), {runId:'scope',sequence:1,agents:[
  {id:'peer',generation:1,execution:'RUNNING',connected:true,observedAt:100},
]});
console.log(JSON.stringify([149,150,151].map(now=>activityRows(state,now,{maxAge:50})[0].pulse)));
'''
        reply = subprocess.run(["node","--input-type=module","-e",script],cwd=Path(__file__).resolve().parents[1],
                               capture_output=True,check=True,timeout=10,encoding="utf-8")
        pulses = json.loads(reply.stdout)
        self.assertEqual(pulses,[True,False,False])
        for as_of, pulse in zip((149,150,151),pulses):
            expected = OracleInput("scope","a"*40,"account",100,50,as_of)
            observed = Observation(pulse,1,"a"*40,"account",frozenset({"scope"}))
            args = {"candidate":"b"*40,"suite_digest":"c"*64}
            self.assertEqual(evaluate(expected,observed,**args)["verdict"],"PASS")
            if as_of>=150:
                broken = evaluate(expected,replace(observed,rendering_running=True),**args)
                self.assertEqual(broken["verdict"],"FAIL")
                self.assertEqual([case for case,valid in broken["cases"].items() if not valid],["stale_active"])

    def test_compare_fixture_baseline_reports_regression_even_if_verdict_stays_fail(self):
        expected = OracleInput("scope", "a"*40, "account", 100, 50, 150)
        observed = Observation(False, 1, "a"*40, "account", frozenset({"scope"}))
        baseline = evaluate(expected,replace(observed,actual_effect_count=2),candidate="b"*40,suite_digest="c"*64)
        candidate = evaluate(expected,replace(observed,rendering_running=True),candidate="d"*40,suite_digest="c"*64)
        record = compare_fixture_baseline(baseline,candidate)
        self.assertEqual(record,compare_fixture_baseline(baseline,candidate))
        change = record["comparison"]
        self.assertEqual(change["regressions"],["stale_active"])
        self.assertEqual(change["improvements"],["exactly_one_effect"])
        self.assertEqual(change["baseline"]["verdict"],"FAIL")
        self.assertEqual(change["candidate"]["verdict"],"FAIL")
        self.assertEqual(change["classification"],"FIXTURE_COMPARISON_ONLY")
        self.assertNotEqual(change["candidate"]["reportSha256"],change["baseline"]["reportSha256"])
        self.assertNotIn("scope\"", canonical(record))

    def test_compare_fixture_baseline_rejects_changed_inputs_and_inconsistent_reports(self):
        expected = OracleInput("scope", "a"*40, "account", 100, 50, 150)
        observed = Observation(False, 1, "a"*40, "account", frozenset({"scope"}))
        baseline = evaluate(expected,observed,candidate="b"*40,suite_digest="c"*64)
        for modified in (evaluate(replace(expected,as_of_ms=151),observed,candidate="d"*40,suite_digest="c"*64),
                         {**baseline,"suiteDigest":"e"*64}):
            with self.assertRaisesRegex(Rejected,"BASELINE_INPUT_MISMATCH"):
                compare_fixture_baseline(baseline,modified)
        for malformed in ({**baseline,"verdict":"FAIL"},
                          {**baseline,"cases":{**baseline["cases"],"extra":False}},
                          {**baseline,"cases":{**baseline["cases"],"stale_active":1}}):
            with self.assertRaisesRegex(Rejected,"INVALID_ORACLE_REPORT"):
                compare_fixture_baseline(baseline,malformed)
