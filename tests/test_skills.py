from dataclasses import replace
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

from dreaming_slp.skills import SkillRegistry, package_digest
from dreaming_slp.store import Principal, Rejected, Store


SUITE = "a" * 64
EVIDENCE = "b" * 64


def make_manifest(skill="guide", version="1.0.0", *, requires=(), deps=None, runtimes=("codex", "pi")):
    return {"id": skill, "version": version, "source": "git:approved-fixture",
            "entry": "docs/SKILL.md", "resources": ["docs/SKILL.md", "docs/sample.txt"],
            "runtimes": list(runtimes), "requires": list(requires), "dependencies": deps or {},
            "trust": "reviewed-source", "license": "MIT"}


def modules(scope, subject, *actions, runs=()):
    grants = {f"{action}@skills/{scope}" for action in actions}
    grants.update(f"skill.use@run/{run}" for run in runs)
    return Principal(subject, frozenset(grants))


class SkillTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = Store(Path(temp.name) / "skills.sqlite")
        self.registry = SkillRegistry(self.store)
        self.scope = "project"
        self.author = modules(self.scope, "bot", "skill.register", "skill.propose")
        self.reviewer = modules(self.scope, "reviewer", "skill.review", "skill.inspect")
        self.operator = modules(self.scope, "operator", "skill.promote", "skill.rollback",
                                "skill.expand", "skill.revoke")
        self.runner = modules(self.scope, "worker", "skill.pin", "skill.load",
                              runs=("r1", "r2", "r3", "r4"))
        self.files = {"docs/SKILL.md": b"read the sample", "docs/sample.txt": b"immutable fixture"}

    def put(self, manifest=None, *, files=None):
        m = manifest or make_manifest()
        f = self.files if files is None else files
        return self.registry.register(self.author, self.scope, m, f, expected_digest=package_digest(m, f))

    def proposal(self, digest, *, skill="guide"):
        return self.registry.propose(self.author, self.scope, skill, digest,
                                     suite_digest=SUITE, objective="fixture objective")

    def review(self, proposal, *, passed=True):
        detail = self.registry.inspect_proposal(self.reviewer, self.scope, proposal)
        self.registry.review(self.reviewer, self.scope, proposal, suite_digest=SUITE,
                             candidate_digest=detail["digest"], baseline_digest=detail["parent"],
                             result_digest=EVIDENCE, passed=passed)

    def activate(self, digest, *, skill="guide"):
        proposal = self.proposal(digest, skill=skill)
        self.review(proposal)
        return self.registry.promote(self.operator, self.scope, proposal)

    def pin(self, run, *, runtime="codex", principal=None):
        return self.registry.pin(principal or self.runner, self.scope, run, "guide", runtime=runtime, grant_revision=4)

    def load(self, run, path="docs/sample.txt", *, principal=None, dependency=None):
        return self.registry.load_resource(principal or self.runner, self.scope, run, "guide", path,
                                           dependency=dependency)

    def test_M11_T01_rollback_only_changes_new_bindings_and_survives_restart(self):
        d1 = self.put()
        self.activate(d1)
        self.assertEqual(self.pin("r1").digest, d1)
        newer = {**self.files, "docs/sample.txt": b"new contents"}
        d2 = self.put(make_manifest(version="1.1.0"), files=newer)
        self.activate(d2)
        self.assertEqual(self.pin("r2").digest, d2)
        self.registry.rollback(self.operator, self.scope, "guide", digest=d1, expected_active=d2)
        self.registry = SkillRegistry(Store(self.store.path))
        self.assertEqual(self.pin("r3").digest, d1)
        self.assertEqual(self.pin("r2").digest, d2)
        self.assertEqual(self.pin("r1").grant_revision, 4)
        self.assertEqual(self.load("r1"), self.files["docs/sample.txt"])
        self.assertEqual(self.load("r2"), newer["docs/sample.txt"])
        self.assertEqual(self.registry.catalog(self.reviewer, self.scope)[0]["digest"], d1)

    def test_catalog_and_proposal_read_committed_state_during_writer(self):
        digest = self.put()
        self.activate(digest)
        pending = self.proposal(self.put(make_manifest(version="1.1.0")))
        real_connect = sqlite3.connect

        def connect(*args, **kwargs):
            return real_connect(*args, **{**kwargs, "timeout": 0})

        with self.store.transaction() as db:
            db.execute("UPDATE skill_versions SET revoked=1 WHERE digest=?", (digest,))
            db.execute("UPDATE skill_proposals SET decision='failed' WHERE id=?", (pending,))
            with mock.patch("dreaming_slp.store.sqlite3.connect", side_effect=connect):
                for method, args, key, expected in (
                    (self.registry.catalog, (), "revoked", 0),
                    (self.registry.inspect_proposal, (pending,), "decision", "pending"),
                ):
                    with self.subTest(read=method.__name__):
                        result = method(self.reviewer, self.scope, *args)
                        first = result[0] if isinstance(result, list) else result
                        self.assertEqual(first[key], expected)

        self.assertEqual(self.registry.catalog(self.reviewer, self.scope)[0]["revoked"], 1)
        self.assertEqual(self.registry.inspect_proposal(self.reviewer, self.scope, pending)["decision"], "failed")

    def test_M11_T02_unsupported_runtime_or_missing_capability_denied(self):
        self.activate(self.put(make_manifest(runtimes=("codex",), requires=("local.read",))))
        with self.assertRaisesRegex(Rejected, "SKILL_RUNTIME_UNSUPPORTED"):
            self.pin("r1", runtime="pi")
        with self.assertRaisesRegex(Rejected, "SCOPE_DENIED"):
            self.pin("r1")
        granted = modules(self.scope, "worker", "skill.pin", "skill.load", "capability:local.read", runs=("r1",))
        self.assertEqual(self.pin("r1", principal=granted).entry, "docs/SKILL.md")
        self.assertEqual(self.load("r1", principal=granted), self.files["docs/sample.txt"])
        with self.assertRaisesRegex(Rejected, "SCOPE_DENIED"):
            self.load("r1")

    def test_M11_T03_changed_bytes_fail_integrity_and_good_pins_keep_loading(self):
        good = self.put()
        self.activate(good)
        self.pin("r1")
        newer = self.put(make_manifest(version="1.1.0"))
        self.activate(newer)
        self.pin("r2")
        with self.store.transaction() as db:
            db.execute("UPDATE skill_files SET content=? WHERE digest=? AND path=?",
                       (b"x" + self.files["docs/sample.txt"][1:], newer, "docs/sample.txt"))
        with self.assertRaisesRegex(Rejected, "SKILL_INTEGRITY"):
            self.load("r2", "docs/SKILL.md")
        self.registry.rollback(self.operator, self.scope, "guide", digest=good, expected_active=newer)
        self.assertEqual(self.load("r1"), self.files["docs/sample.txt"])
        self.assertEqual(self.pin("r3").digest, good)

    def test_M11_T04_self_promotion_and_unreviewed_expansion_are_denied(self):
        d1 = self.put()
        self.activate(d1)
        d2 = self.put(make_manifest(version="2.0.0", requires=("write",)))
        p = self.proposal(d2)
        with self.assertRaisesRegex(Rejected, "SKILL_PROMOTION_DENIED"):
            self.registry.promote(self.operator, self.scope, p)
        self_review = modules(self.scope, self.author.subject, "skill.review")
        with self.assertRaisesRegex(Rejected, "SKILL_REVIEW_INVALID"):
            self.registry.review(self_review, self.scope, p, candidate_digest=d2, baseline_digest=d1,
                                 suite_digest=SUITE, result_digest=EVIDENCE, passed=True)
        self.review(p)
        with self.assertRaisesRegex(Rejected, "SKILL_PROMOTION_DENIED"):
            self.registry.promote(modules(self.scope, "bot", "skill.promote", "skill.expand"), self.scope, p)
        with self.assertRaisesRegex(Rejected, "SCOPE_DENIED"):
            self.registry.promote(modules(self.scope, "operator", "skill.promote"), self.scope, p)
        self.assertEqual(self.pin("r1").digest, d1)

    def test_M11_T05_two_runtime_bindings_have_same_bytes_no_execution(self):
        d = self.put()
        self.activate(d)
        a = self.pin("r1", runtime="codex")
        b = self.pin("r2", runtime="pi")
        self.assertEqual(a.digest, b.digest)
        for binding in (a, b):
            self.assertEqual(self.load(binding.run, binding.entry), self.files["docs/SKILL.md"])
            self.assertEqual(self.load(binding.run), self.files["docs/sample.txt"])
        with self.assertRaisesRegex(Rejected, "SKILL_BINDING_CONFLICT"):
            self.pin("r1", runtime="pi")
        # Registry-bound reads only; no native provider invocation asserted here.

    def test_revocation_fences_old_pins_without_retargeting(self):
        d = self.put()
        self.activate(d)
        self.pin("r1")
        self.registry.revoke(self.operator, self.scope, "guide", d, reason="fixture")
        with self.assertRaisesRegex(Rejected, "SKILL_REVOKED"):
            self.load("r1")
        with self.assertRaisesRegex(Rejected, "SKILL_REVOKED"):
            self.pin("r2")

    def test_scope_and_run_are_required_for_reading_pinned_resources(self):
        self.activate(self.put())
        self.pin("r1")
        with self.assertRaisesRegex(Rejected, "SCOPE_DENIED"):
            self.load("r1", principal=modules("other", "worker", "skill.load", runs=("r1",)))
        with self.assertRaisesRegex(Rejected, "SCOPE_DENIED"):
            self.load("r1", principal=modules(self.scope, "worker", "skill.load", runs=("r2",)))

    def test_path_rejects_traversal_ntfs_aliases_and_case_collisions(self):
        for bad in ("../outside", "/absolute", "C:secret", r"a\b", "device/CON.txt",
                    "file.txt:stream", "dots/.../hidden", "file. ", "docs/./file", "double//path"):
            with self.subTest(bad=bad), self.assertRaisesRegex(Rejected, "INVALID_SKILL_PATH"):
                package_digest({**make_manifest(), "resources": ["docs/SKILL.md", bad]}, {})
        for collision in ("DOCS/skill.md", "docs", "docs/SKILL.md/descendant"):
            with self.assertRaisesRegex(Rejected, "INVALID_SKILL_PATH"):
                package_digest({**make_manifest(), "resources": ["docs/SKILL.md", collision]}, {})
        self.activate(self.put())
        self.pin("r1")
        with self.assertRaisesRegex(Rejected, "INVALID_SKILL_PATH"):
            self.load("r1", "../elsewhere")
        with self.assertRaisesRegex(Rejected, "SKILL_RESOURCE_NOT_FOUND"):
            self.load("r1", "docs/missing.txt")

    def test_dependencies_pinned_and_checked_within_scope(self):
        dep = self.put(make_manifest(skill="dependency", runtimes=("codex",)))
        main = self.put(make_manifest(deps={"dependency": dep}))
        self.activate(main)
        self.pin("r1")
        self.assertEqual(self.load("r1", dependency="dependency"), self.files["docs/sample.txt"])
        with self.assertRaisesRegex(Rejected, "SKILL_RUNTIME_UNSUPPORTED"):
            self.pin("r2", runtime="pi")
        with self.assertRaisesRegex(Rejected, "SKILL_DEPENDENCY_CYCLE"):
            self.put(make_manifest(version="2.0.0", deps={"guide": main}))
        with self.assertRaisesRegex(Rejected, "SKILL_PACKAGE_MISSING"):
            self.put(make_manifest(version="2.0.0", deps={"missing": dep}))

    def test_stale_review_and_conflicting_reimport_fail(self):
        d1 = self.put()
        self.assertEqual(self.put(), d1)
        with self.assertRaisesRegex(Rejected, "SKILL_VERSION_CONFLICT"):
            self.put(files={**self.files, "docs/sample.txt": b"different"})
        d2 = self.put(make_manifest(version="1.1.0"))
        p = self.proposal(d1)
        self.review(p)
        self.activate(d2)
        with self.assertRaisesRegex(Rejected, "SKILL_ACTIVE_CHANGED"):
            self.registry.promote(self.operator, self.scope, p)

    def test_evaluation_must_match_candidate_suite_and_baseline(self):
        digest = self.put()
        p = self.proposal(digest)
        for wrong in ({"candidate_digest": "c" * 64}, {"suite_digest": "c" * 64},
                      {"baseline_digest": "c" * 64}):
            params = dict(suite_digest=SUITE, candidate_digest=digest, baseline_digest=None,
                          result_digest=EVIDENCE, passed=True)
            params.update(wrong)
            with self.assertRaisesRegex(Rejected, "SKILL_REVIEW_INVALID"):
                self.registry.review(self.reviewer, self.scope, p, **params)
        self.review(p, passed=False)
        with self.assertRaisesRegex(Rejected, "SKILL_PROMOTION_DENIED"):
            self.registry.promote(self.operator, self.scope, p)

    def test_document_staging_preserves_relative_bytes_for_two_host_readers(self):
        dep = self.put(make_manifest(skill="library"))
        dig = self.put(make_manifest(deps={"library":dep}))
        self.activate(dig)
        for run, runtime in (("r1","codex"),("r2","pi")):
            binding = self.pin(run,runtime=runtime)
            with self.registry.stage_document_skill(self.runner,binding,scratch=self.store.path.parent) as stage:
                self.assertEqual(stage.binding.runtime,runtime)
                self.assertEqual(stage.entry.read_bytes(),self.files["docs/SKILL.md"])
                self.assertEqual(stage.dependency_entries,(("library",stage.root/dep/"docs/SKILL.md"),))
                raw = subprocess.check_output([sys.executable,"-I","-B","-c",
                    "from pathlib import Path; import sys; sys.stdout.buffer.write(Path('sample.txt').read_bytes())"],
                    cwd=stage.entry.parent,timeout=10)
                self.assertEqual(raw,self.files["docs/sample.txt"])
            self.assertFalse(stage.root.exists())

    def test_document_staging_requires_live_pin_and_does_not_export_scripts(self):
        manifest=make_manifest()
        manifest["resources"].append("docs/worker.py")
        files={**self.files,"docs/worker.py":b"raise RuntimeError('never run')"}
        digest=self.put(manifest,files=files)
        self.activate(digest)
        binding=self.pin("r1")
        scratch=self.store.path.parent
        for bad in (replace(binding,entry="docs/sample.txt"),replace(binding,grant_revision=99)):
            with self.assertRaisesRegex(Rejected,"SKILL_BINDING_CONFLICT"):
                with self.registry.stage_document_skill(self.runner,bad,scratch=scratch):
                    self.fail("wrong binding staged")
        with self.assertRaisesRegex(Rejected,"SKILL_DOCUMENT_ONLY"):
            with self.registry.stage_document_skill(self.runner,binding,scratch=scratch):
                self.fail("script staged")
        self.assertEqual(list(scratch.glob("slp-document-skill-*")),[])
        self.registry.revoke(self.operator,self.scope,"guide",digest,reason="fixture")
        with self.assertRaisesRegex(Rejected,"SKILL_REVOKED"):
            with self.registry.stage_document_skill(self.runner,binding,scratch=scratch):
                self.fail("revoked skill staged")

    def test_document_staging_rechecks_dependency_digest_after_copy(self):
        dependency = self.put(make_manifest(skill="library"))
        self.activate(self.put(make_manifest(deps={"library": dependency})))
        binding = self.pin("r1")
        scratch = self.store.path.parent
        original_open = Path.open
        changed = False

        def open_after_fixture_corruption(path, mode="r", *args, **kwargs):
            nonlocal changed
            if mode == "xb" and not changed:
                changed = True
                with self.store.transaction() as db:
                    db.execute("UPDATE skill_files SET content=? WHERE scope=? AND digest=? AND path=?",
                               (b"invalid fixture bytes", self.scope, dependency, "docs/sample.txt"))
            return original_open(path, mode, *args, **kwargs)

        with mock.patch.object(Path, "open", open_after_fixture_corruption):
            with self.assertRaisesRegex(Rejected, "SKILL_INTEGRITY"):
                with self.registry.stage_document_skill(self.runner, binding, scratch=scratch):
                    self.fail("stale graph reached the host reader")
        self.assertTrue(changed)
        self.assertEqual(list(scratch.glob("slp-document-skill-*")), [])

    def test_skill_stage_rejects_store_change_during_copy_even_if_pin_matches(self):
        self.activate(self.put())
        binding = self.pin("r1")
        scratch = self.store.path.parent
        original_open = Path.open
        changed = False

        def open_after_restore(path, mode="r", *args, **kwargs):
            nonlocal changed
            if mode == "xb" and not changed:
                changed = True
                self.store.rotate_restored_instance(Principal("fixture-restore",frozenset({"checkpoint.restore@system"})))
            return original_open(path, mode, *args, **kwargs)

        with mock.patch.object(Path,"open",open_after_restore):
            with self.assertRaisesRegex(Rejected,"^STORE_INSTANCE_CHANGED$"):
                with self.registry.stage_document_skill(self.runner,binding,scratch=scratch):
                    self.fail("old store's staging copy reached the reader")
        self.assertTrue(changed)
        self.assertEqual(list(scratch.glob("slp-document-skill-*")),[])
        reopened = SkillRegistry(Store(self.store.path))
        with self.assertRaisesRegex(Rejected,"^STORE_INSTANCE_CHANGED$"):
            with reopened.stage_document_skill(self.runner,binding,scratch=scratch):
                self.fail("the old binding was reused after reopening")
        fresh = self.pin("r1")
        self.assertEqual(fresh.digest,binding.digest)
        with reopened.stage_document_skill(self.runner,fresh,scratch=scratch) as stage:
            self.assertEqual(stage.entry.read_bytes(),self.files["docs/SKILL.md"])
        self.assertFalse(stage.root.exists())

    def test_document_paths_reject_windows_prefix_case_and_short_alias(self):
        for name in ("DOCS/other.txt","docs/CONIN$.txt","docs/AUX .txt","docs/FOLDER~1/data.txt"):
            with self.subTest(name=name),self.assertRaisesRegex(Rejected,"INVALID_SKILL_PATH"):
                package_digest({**make_manifest(),"resources":[*self.files,name]}, {})

    def test_task_pin_metadata_respects_exact_run_scope_and_does_not_read_packages(self):
        from dreaming_slp.kernel import Kernel
        from dreaming_slp.skills import inspect_task_pins
        first = self.put()
        self.activate(first)
        self.pin("r1")
        second = self.put(make_manifest(version="1.1.0"),files={**self.files,"docs/sample.txt":b"version two"})
        self.activate(second)
        kernel = Kernel(self.store)
        grants = frozenset({"CreateRun@run/r1","CreateRun@run/r2","read@run/r1","read@run/r2",
                            "skill.inspect_task@run/r1","skill.inspect_task@run/r2","skill.inspect@skills/project"})
        owner = Principal("owner",grants)
        leads = Principal("lead",frozenset({"AddTask@run/r1","AddTask@run/r2","Assign@run/r1"}))
        for run in ("r1","r2"):
            kernel.command(owner,run,"CreateRun",{"key":"r","version":0,"generation":1,
                           "payload":{"objective":"Fixture","lead":"lead","supervisor":"review"}})
            kernel.command(leads,run,"AddTask",{"key":"t","version":1,"generation":1,
                           "payload":{"taskId":"T","criteria":["fixture"],"requiredSkills":["guide","unknown"],
                                      "contract":{"goal":"local","scope":"fixture","output":"note"}}})
        slot = self.store.snapshot(owner,"run/r1",include_instance=True)["storeInstance"]
        target = {"taskId":"T","attempt":0,"generation":1,"sequence":2,"storeInstance":slot}
        with mock.patch.object(SkillRegistry,"_artifact",side_effect=AssertionError("read-only must not read bytes")):
            one = inspect_task_pins(self.store,owner,"run/r1",self.scope,target)
            two = inspect_task_pins(self.store,owner,"run/r2",self.scope,target)
        self.assertEqual((one["skills"][0]["state"],one["skills"][0]["digest"]),("PINNED",first))
        self.assertEqual((two["skills"][0]["state"],two["skills"][0]["digest"]),("UNPINNED_DEFAULT",second))
        self.assertEqual(one["skills"][1]["state"],"NOT_INSTALLED")
        self.assertEqual(one["skills"][0]["packageIntegrity"],"NOT_CHECKED")
        self.assertNotIn("docs",repr(one))
        self.registry.revoke(self.operator,self.scope,"guide",first,reason="fixture")
        self.assertEqual(inspect_task_pins(self.store,owner,"run/r1",self.scope,target)["skills"][0]["state"],"REVOKED")
        with self.assertRaisesRegex(Rejected,"SCOPE_DENIED"):
            inspect_task_pins(self.store,Principal("foreign",grants),"run/r1",self.scope,target)
        kernel.command(leads,"r1","Assign",{"key":"a","version":2,"generation":1,
                       "payload":{"taskId":"T","peer":"P","worktree":"W","reviewer":"other-reviewer"}})
        with self.assertRaisesRegex(Rejected,"SKILL_TARGET_CHANGED"):
            inspect_task_pins(self.store,owner,"run/r1",self.scope,target)
        self.store.rotate_restored_instance(Principal("restore",frozenset({"checkpoint.restore@system"})))
        with self.assertRaisesRegex(Rejected,"STORE_INSTANCE_CHANGED"):
            inspect_task_pins(self.store,owner,"run/r1",self.scope,{**target,"sequence":3,"attempt":1})

    def test_owner_checks_bound_skill_only_and_reports_bad_dependencies_without_contents(self):
        from dreaming_slp.kernel import Kernel
        from dreaming_slp.skills import inspect_task_pins
        dep = self.put(make_manifest(skill="dependency"))
        pinned = self.put(make_manifest(deps={"dependency":dep}))
        self.activate(pinned)
        self.pin("r1")
        owner = Principal("human",frozenset({"CreateRun@run/r1","read@run/r1","skill.inspect_task@run/r1",
                                             "skill.inspect@skills/project"}))
        kernel = Kernel(self.store)
        kernel.command(owner,"r1","CreateRun",{"version":0,"generation":1,"key":"create",
            "payload":{"objective":"Fixture","lead":"lead","supervisor":"super"}})
        kernel.command(Principal("lead",frozenset({"AddTask@run/r1"})),"r1","AddTask",{
            "version":1,"generation":1,"key":"task","payload":{"taskId":"T","criteria":["local"],
            "contract":{"goal":"fixture","scope":"local","output":"note"},"requiredSkills":["guide"]}})
        target = {"taskId":"T","attempt":0,"generation":1,"sequence":2,"verifySkill":"guide","verifyDigest":pinned,
                  "storeInstance":self.store.snapshot(owner,"run/r1",include_instance=True)["storeInstance"]}
        def inspect(change=None):
            return inspect_task_pins(self.store,owner,"run/r1",self.scope,{**target,**(change or {})})["skills"][0]
        with self.assertRaisesRegex(Rejected,"SKILL_TARGET_CHANGED"):
            inspect({"verifySkill":"dependency","verifyDigest":dep})
        self.assertEqual(inspect()["packageIntegrity"],"VERIFIED")
        self.assertEqual(inspect()["declaredRuntime"],"SUPPORTED")
        self.assertEqual(inspect()["nativeLoad"],"NOT_TESTED")
        with self.store.transaction() as db:
            db.execute("UPDATE skill_files SET content=zeroblob(4194305) WHERE scope=? AND digest=? AND path=?",
                       (self.scope,dep,"docs/sample.txt"))
        bad = inspect()
        self.assertEqual((bad["packageIntegrity"],bad["integrityReason"]),("FAILED","SKILL_INTEGRITY"))
        self.assertNotIn("docs",repr(bad))
        self.assertNotIn("declaredRuntime",bad)
