from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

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
