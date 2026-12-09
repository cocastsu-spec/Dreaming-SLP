import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, mock

from dreaming_slp.a2a import A2AGateway, MAX_ARTIFACT_BYTES
from dreaming_slp.checkpoints import Checkpoints
from dreaming_slp.kernel import Kernel
from dreaming_slp.store import Principal, Rejected, Store
from scripts.stage_orca import stage


WORK = {"goal": "Validate fixture output", "scope": "one synthetic input", "output": "a report"}


def principal(subject, *grants):
    return Principal(subject, frozenset(grants))


def artifact(content=b"fixture output"):
    return {"name": "report.txt", "sha256": sha256(content).hexdigest(), "content": content}


class A2ATests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(Path(tmp.name) / "a2a.sqlite")
        self.gateway = A2AGateway(self.store)
        self.kernel = Kernel(self.store)
        self.admin = principal("admin", "a2a.admin@a2a/project", "a2a.discover@a2a/project")
        self.gateway.register_endpoint(self.admin, "project", "endpoint-a", subject="remote-a", label="Lab A")
        self.gateway.register_endpoint(self.admin, "project", "endpoint-b", subject="remote-b", label="Lab B")
        self.remote = principal("remote-a", "a2a.reply@endpoint/endpoint-a", "a2a.read_task@endpoint/endpoint-a")
        self.other = principal("remote-b", "a2a.reply@endpoint/endpoint-b", "a2a.read_task@endpoint/endpoint-b")
        self.operator = principal("lead", "a2a.cancel@run/R", "a2a.inspect@run/R", "a2a.artifact@run/R")
        self.peer = principal("engineer", "a2a.use@a2a/project", "a2a.dispatch@run/R", "Handback@run/R")
        self.set_up_kernel()

    def state(self):
        return self.store.snapshot(principal("local", "read@run/R"), "run/R")

    def kernel_command(self, subject, action, **payload):
        try:
            saved = self.state()
            seq, generation = saved["sequence"], saved["generation"]
        except Rejected:
            seq, generation = 0, 1
        return self.kernel.command(principal(subject, f"{action}@run/R"), "R", action,
                                   {"version": seq, "generation": generation, "key": f"test-{seq}", "payload": payload})

    def set_up_kernel(self):
        self.kernel_command("human", "CreateRun", lead="lead", supervisor="supervisor", objective="A2A fixture")
        self.kernel_command("lead", "AddTask", taskId="job", dependencies=[], criteria=["correct"],
                            contract={"goal": "fixture", "scope": "test scope", "output": "review"})
        self.kernel_command("lead", "Assign", taskId="job", peer="engineer", reviewer="reviewer", worktree="wt")
        self.kernel_command("worker", "ConfirmNativeBinding", taskId="job", peer="engineer", worktree="wt",
                            provider="codex", thread="native", attempt=1)

    def dispatch(self, *, key="one", work=None, actor=None, endpoint="endpoint-a"):
        return self.gateway.dispatch(actor or self.peer, "project", "R", "job", endpoint,
                                     key=key, work=WORK if work is None else work)

    def return_artifacts(self, d, *, message="result-1", items=None, actor=None, endpoint="endpoint-a"):
        return self.gateway.handback(actor or self.remote, endpoint, d["dispatch"],
                                     correlation=d["correlation"], message=message,
                                     artifacts=[artifact()] if items is None else items)

    def test_G02_repeat_handback_requires_local_review_and_lead_accept(self):
        d = self.dispatch()
        self.assertEqual(self.gateway.task_for_endpoint(self.remote, "endpoint-a", d["dispatch"],
                         correlation=d["correlation"]), {"dispatch": d["dispatch"], "correlation": d["correlation"], "work": WORK})
        first = self.return_artifacts(d)
        self.assertEqual(first["state"], "awaiting_slp_review")
        self.gateway = A2AGateway(Store(self.store.path))
        self.assertEqual(self.return_artifacts(d), first)
        self.assertEqual(self.return_artifacts(d, message="same-content-second-id"), first)
        task = self.state()["state"]["tasks"]["job"]
        self.assertEqual((task["status"], task["peer"], task["attempt"]), ("REVIEWING", "engineer", 1))
        self.assertEqual(len(task["history"]), 1)
        events = self.store.events(principal("local", "read@run/R"), "run/R")
        self.assertEqual([event["type"] for event in events].count("Handback"), 1)
        remote_accept = {"version": self.state()["sequence"], "generation": 1, "key": "malicious-accept",
                         "payload": {"taskId": "job", "attempt": 1, "digest": first["digest"]}}
        for action in ("AcceptTask", "Assign", "Review"):
            with self.assertRaisesRegex(Rejected, "SCOPE_DENIED"):
                self.kernel.command(self.remote, "R", action, remote_accept)
        with self.assertRaisesRegex(Rejected, "INSUFFICIENT_EVIDENCE"):
            self.kernel_command("lead", "AcceptTask", taskId="job", attempt=1, digest=first["digest"])
        self.kernel_command("reviewer", "Review", taskId="job", attempt=1, digest=first["digest"], checks={"correct": True})
        accepted = self.kernel_command("lead", "AcceptTask", taskId="job", attempt=1, digest=first["digest"])
        self.assertEqual(accepted["data"]["status"], "ACCEPTED")
        self.assertEqual(self.return_artifacts(d, message="after-review"), first)
        output = self.gateway.read_artifact(self.operator, "R", task["evidence"][0])
        self.assertEqual(output["content"], artifact()["content"])
        self.assertEqual(output["provenance"], {"dispatch": d["dispatch"], "endpoint": "endpoint-a",
                                               "correlation": d["correlation"], "task": "job", "attempt": 1})

    def test_concurrent_duplicate_results_are_atomically_once(self):
        d = self.dispatch()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda i: self.return_artifacts(d, message=f"dup-{i}"), range(2)))
        self.assertEqual(results[0], results[1])
        with self.store.transaction() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM a2a_artifacts").fetchone()[0], 1)
        self.assertEqual(len(self.state()["state"]["tasks"]["job"]["history"]), 1)

    def test_credentials_scope_and_correlation_cannot_be_swapped(self):
        self.assertEqual([e["id"] for e in self.gateway.discover(self.admin, "project")], ["endpoint-a", "endpoint-b"])
        with self.assertRaisesRegex(Rejected, "SCOPE_DENIED"):
            self.gateway.discover(self.remote, "project")
        d = self.dispatch()
        with self.assertRaisesRegex(Rejected, "A2A_BINDING_MISMATCH"):
            self.return_artifacts(d, actor=self.other, endpoint="endpoint-b")
        with self.assertRaisesRegex(Rejected, "SCOPE_DENIED"):
            self.return_artifacts(d, actor=principal("remote-b", "a2a.reply@endpoint/endpoint-a"))
        with self.assertRaisesRegex(Rejected, "A2A_BINDING_MISMATCH"):
            self.return_artifacts({**d, "correlation": "incorrect"})
        self.assertEqual(self.state()["state"]["tasks"]["job"]["status"], "IN_PROGRESS")

    def test_cancel_and_endpoint_revocation_fence_late_delivery(self):
        d = self.dispatch()
        cancelled = self.gateway.cancel(self.operator, "R", d["dispatch"])
        self.assertFalse(cancelled["remoteAck"])
        self.assertEqual(self.gateway.cancel(self.operator, "R", d["dispatch"]), cancelled)
        with self.assertRaisesRegex(Rejected, "A2A_STALE_DISPATCH"):
            self.return_artifacts(d)
        fresh = self.dispatch(key="second")
        gen = self.gateway.set_enabled(self.admin, "project", "endpoint-a", enabled=False, expected_generation=1)
        self.gateway.set_enabled(self.admin, "project", "endpoint-a", enabled=True, expected_generation=gen)
        with self.assertRaisesRegex(Rejected, "A2A_STALE_DISPATCH"):
            self.return_artifacts(fresh)
        self.assertEqual(self.gateway.inspect(self.operator, "R", fresh["dispatch"])["state"], "fenced")
        self.assertNotEqual(self.dispatch(key="third")["dispatch"], d["dispatch"])

    def test_stopped_run_and_revised_attempt_fence_callbacks(self):
        d = self.dispatch()
        first = self.return_artifacts(d)
        self.kernel_command("reviewer", "Review", taskId="job", attempt=1, digest=first["digest"],
                            checks={"correct": False}, findings=["repair"])
        self.kernel_command("lead", "RequestRevision", taskId="job", attempt=1, digest=first["digest"])
        self.kernel_command("worker", "ConfirmNativeBinding", taskId="job", peer="engineer", worktree="wt",
                            provider="codex", thread="native", attempt=2)
        with self.assertRaisesRegex(Rejected, "A2A_STALE_DISPATCH"):
            self.return_artifacts(d)
        fresh = self.dispatch(key="second-attempt")
        self.kernel_command("lead", "StopRun")
        with self.assertRaisesRegex(Rejected, "A2A_TASK_UNAVAILABLE"):
            self.return_artifacts(fresh)

    def test_digest_invalid_and_changed_duplicate_rejected(self):
        d = self.dispatch()
        bad = {**artifact(), "sha256": "a" * 64}
        with self.assertRaisesRegex(Rejected, "A2A_ARTIFACT_INTEGRITY"):
            self.return_artifacts(d, items=[bad])
        oversized = artifact(b"x" * (MAX_ARTIFACT_BYTES + 1))
        with self.assertRaisesRegex(Rejected, "A2A_ARTIFACT_LIMIT"):
            self.return_artifacts(d, items=[oversized])
        with self.assertRaisesRegex(Rejected, "A2A_INVALID_ARTIFACT"):
            self.return_artifacts(d, items=[{**artifact(), "name": "../outside"}])
        self.return_artifacts(d)
        for message in ("result-1", "new-id"):
            with self.assertRaisesRegex(Rejected, "IDEMPOTENCY_CONFLICT"):
                self.return_artifacts(d, message=message, items=[artifact(b"changed")])

    def test_transaction_rolls_back_artifacts_when_kernel_rejects(self):
        d = self.dispatch()
        with mock.patch.object(self.gateway.kernel, "command", side_effect=Rejected("FIXTURE_FAIL")):
            with self.assertRaisesRegex(Rejected, "FIXTURE_FAIL"):
                self.return_artifacts(d)
        with self.store.transaction() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM a2a_artifacts").fetchone()[0], 0)
        self.assertEqual(self.state()["state"]["tasks"]["job"]["status"], "IN_PROGRESS")
        self.assertEqual(self.return_artifacts(d)["state"], "awaiting_slp_review")

    def test_dispatch_is_bounded_and_only_assigned_peer_can_delegate(self):
        d = self.dispatch()
        self.assertEqual(self.dispatch(), d)
        with self.assertRaisesRegex(Rejected, "IDEMPOTENCY_CONFLICT"):
            self.dispatch(work={**WORK, "goal": "different"})
        with self.assertRaisesRegex(Rejected, "A2A_ALREADY_DISPATCHED"):
            self.dispatch(key="different-key")
        with self.assertRaisesRegex(Rejected, "SCOPE_DENIED"):
            self.dispatch(actor=principal("unassigned", *self.peer.grants))
        with self.assertRaisesRegex(Rejected, "VALIDATION"):
            self.dispatch(work={**WORK, "goal": "x" * 8193})

    def test_status_monotonic_and_never_accepts(self):
        d = self.dispatch()
        def status(message, sequence, state):
            return self.gateway.status(self.remote, "endpoint-a", d["dispatch"],
                                       correlation=d["correlation"], message=message, sequence=sequence, state=state)
        received = status("one", 1, "running")
        self.assertEqual(status("one", 1, "running"), received)
        with self.assertRaisesRegex(Rejected, "A2A_STALE_STATUS"):
            status("different", 1, "running")
        with self.assertRaisesRegex(Rejected, "A2A_STATUS_UNSUPPORTED"):
            status("accept", 2, "accepted")
        self.assertEqual(status("two", 2, "failed")["state"], "failed")
        with self.assertRaisesRegex(Rejected, "A2A_STALE_DISPATCH"):
            self.return_artifacts(d)
        self.assertEqual(self.state()["state"]["tasks"]["job"]["status"], "IN_PROGRESS")

    def test_artifact_readback_reauthenticated_and_rehashed(self):
        d = self.dispatch()
        self.return_artifacts(d)
        artifact_id, = self.state()["state"]["tasks"]["job"]["evidence"]
        with self.assertRaisesRegex(Rejected, "SCOPE_DENIED"):
            self.gateway.read_artifact(self.remote, "R", artifact_id)
        with self.assertRaisesRegex(Rejected, "A2A_ARTIFACT_NOT_FOUND"):
            self.gateway.read_artifact(principal("reviewer", "a2a.artifact@run/Q"), "Q", artifact_id)
        with self.store.transaction() as db:
            db.execute("UPDATE a2a_artifacts SET content=? WHERE id=?", (b"mutated", artifact_id))
        with self.assertRaisesRegex(Rejected, "A2A_ARTIFACT_INTEGRITY"):
            self.gateway.read_artifact(self.operator, "R", artifact_id)

    def test_checkpoint_migrates_isolated_v1_and_preserves_a2a_artifacts(self):
        receipt = self.return_artifacts(self.dispatch())
        root = self.store.path.parent
        with self.store.transaction() as db:
            db.execute("DROP TABLE kernel_worktree_refs")
            db.execute("PRAGMA user_version=1")
        backups = Checkpoints(self.store,root/"backups")
        actor = principal("recovery","checkpoint.capture@system","checkpoint.restore@system","memory.backup@system")
        backups.capture(actor,"legacy")
        destination = root/"restored.sqlite"
        self.assertEqual(backups.restore(actor,"legacy",destination=destination)["artifactsVerified"],1)
        with closing(sqlite3.connect(destination)) as candidate:
            self.assertEqual(candidate.execute("PRAGMA user_version").fetchone()[0],2)
            self.assertEqual(candidate.execute("SELECT stream,task FROM kernel_worktree_refs WHERE worktree='wt'").fetchone(),
                             ("run/R","job"))
        recovered = A2AGateway(Store(destination))
        copy = recovered.read_artifact(self.operator,"R",receipt["evidence"][0])
        self.assertEqual(copy["content"],artifact()["content"])
        self.assertEqual(copy["sha256"],artifact()["sha256"])
        with closing(sqlite3.connect(self.store.path)) as original:
            self.assertEqual(original.execute("PRAGMA user_version").fetchone()[0],1)
            self.assertEqual(original.execute("SELECT COUNT(*) FROM a2a_artifacts").fetchone()[0],1)

    def test_restore_detects_missing_or_modified_artifact_even_with_matching_file_hash(self):
        receipt = self.return_artifacts(self.dispatch())
        root = self.store.path.parent
        backups = Checkpoints(self.store,root/"backups")
        actor = principal("recovery","checkpoint.capture@system","checkpoint.restore@system","memory.backup@system")
        cases = [("missing","DELETE FROM a2a_artifacts WHERE id=?","CHECKPOINT_ARTIFACT_MISSING"),
                 ("modified","UPDATE a2a_artifacts SET content=zeroblob(size) WHERE id=?","CHECKPOINT_ARTIFACT_INTEGRITY")]
        for name, sql, expected in cases:
            with self.subTest(name=name):
                backups.capture(actor,name)
                fixture = root/"backups"/name
                source = fixture/"state.sqlite"
                with closing(sqlite3.connect(source)) as copy, copy:
                    copy.execute(sql,(receipt["evidence"][0],))
                changed = source.read_bytes()
                manifest = fixture/"manifest.json"
                metadata = json.loads(manifest.read_bytes())
                metadata.update(sha256=sha256(changed).hexdigest(),size=len(changed))
                manifest.write_text(json.dumps(metadata),encoding="utf-8")
                dest = root/(name+".sqlite")
                with self.assertRaisesRegex(Rejected,expected):
                    backups.restore(actor,name,destination=dest)
                self.assertFalse(dest.exists())
        pristine = self.gateway.read_artifact(self.operator,"R",receipt["evidence"][0])
        self.assertEqual(pristine["content"],artifact()["content"])


    def test_packaged_checkpoint_migrates_legacy_copy_and_rejects_missing_artifact(self):
        receipt = self.return_artifacts(self.dispatch())
        root = self.store.path.parent.resolve()
        data, backups, destination, refused = (
            root / name for name in ("Dữ liệu cũ", "Bản sao", "Khôi phục", "Từ chối")
        )
        for directory in (data, backups, destination, refused):
            directory.mkdir()
        legacy = data / "dreaming-slp.sqlite"
        with closing(sqlite3.connect(self.store.path)) as source, closing(sqlite3.connect(legacy)) as copy:
            source.backup(copy)
            with copy:
                copy.execute("DROP TABLE kernel_worktree_refs")
                copy.execute("PRAGMA user_version=1")
        original = sha256(legacy.read_bytes()).hexdigest()
        plugin = root / "Gói thử"
        stage(plugin, data, Path(sys.executable))
        command = [sys.executable, "-B", "-E", "-s", "-X", "utf8", "-m",
                   "dreaming_slp.checkpoint_admin", "--data", str(data), "--backups", str(backups)]

        def run(*args):
            result = subprocess.run(command + list(args), cwd=plugin / "runtime", capture_output=True,
                                    encoding="utf-8", timeout=15)
            self.assertEqual(result.stderr, "")
            self.assertNotIn(str(root), result.stdout)
            return result.returncode, json.loads(result.stdout)

        code, captured = run("capture", "legacy")
        self.assertEqual((code, captured.get("ok")), (0, True), captured)
        code, rehearsed = run("rehearse", "legacy", "--destination-data", str(destination))
        self.assertEqual((code, rehearsed["result"]["status"], rehearsed["result"]["artifactsVerified"]),
                         (0, "rehearsed", 1))
        self.assertEqual(list(destination.iterdir()), [])
        code, restored = run("restore", "legacy", "--destination-data", str(destination))
        self.assertEqual((code, restored["result"]["artifactsVerified"], restored["installedAcceptance"]),
                         (0, 1, "NOT_RUN"))
        dest_db = destination / legacy.name
        with closing(sqlite3.connect(dest_db.as_uri() + "?mode=ro", uri=True)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 2)
            self.assertEqual(db.execute("SELECT stream,task FROM kernel_worktree_refs WHERE worktree='wt'").fetchone(),
                             ("run/R", "job"))
            self.assertEqual(db.execute("SELECT digest,content FROM a2a_artifacts WHERE id=?",
                                        (receipt["evidence"][0],)).fetchone(),
                             (artifact()["sha256"], artifact()["content"]))

        code, _ = run("capture", "incomplete")
        self.assertEqual(code, 0)
        damaged = backups / "incomplete" / "state.sqlite"
        with closing(sqlite3.connect(damaged)) as db, db:
            db.execute("DELETE FROM a2a_artifacts WHERE id=?", (receipt["evidence"][0],))
        # Recompute the outer checksum so refusal must come from the missing
        # handback artifact, not a failed whole-file checksum.
        marker = damaged.with_name("manifest.json")
        payload = json.loads(marker.read_bytes())
        raw = damaged.read_bytes()
        payload.update(sha256=sha256(raw).hexdigest(), size=len(raw))
        marker.write_text(json.dumps(payload), encoding="utf-8")
        for verb in ("rehearse", "restore"):
            self.assertEqual(run(verb, "incomplete", "--destination-data", str(refused)),
                             (2, {"ok": False, "error": "CHECKPOINT_ARTIFACT_MISSING"}))
            self.assertEqual(list(refused.iterdir()), [])
        self.assertEqual(sha256(legacy.read_bytes()).hexdigest(), original)
