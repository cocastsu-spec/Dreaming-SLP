from contextlib import redirect_stdout
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from dreaming_slp.skills import SkillRegistry
from dreaming_slp.store import Principal, Rejected, Store
from scripts.stage_orca import stage


class LocalSkillImportTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="Skill tài liệu ")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.source = self.root / "source"
        self.source.mkdir()
        self.data = self.root / "Dữ liệu riêng"
        self.data.mkdir()
        self.stage = self.root / "Orca thử"
        stage(self.stage, self.data, Path(sys.executable))
        self.store = Store(self.data / "dreaming-slp.sqlite")
        self.registry = SkillRegistry(self.store)
        self.files = {"SKILL.md": "See ./template.md and ./references/ghi chú.txt\r\n".encode(),
                      "template.md": "Mẫu cũ\r\n".encode(), "references/ghi chú.txt": b"nested\n"}
        for name, doc in self.files.items():
            target = self.source / name
            target.parent.mkdir(exist_ok=True, parents=True)
            target.write_bytes(doc)
        (self.source / "not-in-manifest.txt").write_text("unlisted")
        self.manifest = {"id":"local-doc","version":"1.0.0","source":"owner-selected","entry":"SKILL.md",
                         "resources":list(self.files), "runtimes":["codex","pi"], "dependencies":{},
                         "requires":[],"trust":"untrusted","license":"MIT"}

    def invoke(self, manifest, *, expected=None):
        command = [sys.executable,"-B","-E","-s","-X","utf8","-m","dreaming_slp.skill_import","--source-dir",str(self.source)]
        if expected is None:
            command += ["inspect"]
        else:
            command += ["register","--data",str(self.data),"--scope","project","--expected-digest",expected]
        proc = subprocess.run(command,input=json.dumps(manifest).encode(),capture_output=True,timeout=15,
                              cwd=self.stage / "runtime")
        self.assertIn(proc.returncode,(0,2),proc.stderr.decode("utf-8",errors="replace"))
        self.assertNotIn(str(self.source),proc.stdout.decode())
        return json.loads(proc.stdout)

    def test_companion_bytes_are_imported_and_staged_only_under_reviewed_pin(self):
        author = Principal("author",frozenset({"skill.propose@skills/project"}))
        reviewer = Principal("reviewer",frozenset({"skill.review@skills/project"}))
        operator = Principal("operator",frozenset({"skill.promote@skills/project","skill.inspect@skills/project"}))
        host = Principal("host",frozenset({"skill.pin@skills/project","skill.load@skills/project",
                                           "skill.use@run/first","skill.use@run/second"}))
        def propose(digest):
            return self.registry.propose(author,"project","local-doc",digest,suite_digest="1"*64,objective="fixture")

        def review_activate(proposal, digest, baseline):
            self.registry.review(reviewer,"project",proposal,suite_digest="1"*64,result_digest="2"*64,
                                 candidate_digest=digest,baseline_digest=baseline,passed=True)
            self.registry.promote(operator,"project",proposal)

        v1 = self.invoke(self.manifest)["result"]
        self.assertEqual(v1["resourceCount"],3)
        d1 = v1["digest"]
        self.assertEqual(self.invoke(self.manifest,expected=d1)["result"]["status"],"REGISTERED_ONLY")
        self.assertEqual(self.registry.catalog(operator,"project"),[])
        review_activate(propose(d1),d1,None)
        pin = self.registry.pin(host,"project","first","local-doc",runtime="codex")

        new_bytes = "Mẫu mới\r\n".encode()
        (self.source / "template.md").write_bytes(new_bytes)
        changed = self.invoke(self.manifest)["result"]["digest"]
        self.assertNotEqual(changed,d1)
        self.assertEqual(self.invoke(self.manifest,expected=d1)["error"],"SKILL_INTEGRITY")
        self.assertEqual(self.invoke(self.manifest,expected=changed)["error"],"SKILL_VERSION_CONFLICT")
        updated = {**self.manifest,"version":"1.1.0"}
        d2 = self.invoke(updated)["result"]["digest"]
        self.assertTrue(self.invoke(updated,expected=d2)["ok"])
        pending = propose(d2)
        with self.assertRaisesRegex(Rejected,"SKILL_PROMOTION_DENIED"):
            self.registry.promote(operator,"project",pending)
        self.assertEqual(self.registry.catalog(operator,"project")[0]["digest"],d1)
        review_activate(pending,d2,d1)
        newer = self.registry.pin(host,"project","second","local-doc",runtime="pi")

        for binding, expected in [(pin,self.files),(newer,{**self.files,"template.md":new_bytes})]:
            with self.registry.stage_document_skill(host,binding,scratch=self.root) as staged:
                root = staged.entry.parent
                self.assertEqual({p.relative_to(root).as_posix():p.read_bytes()
                                  for p in root.rglob("*") if p.is_file()}, expected)
            self.assertFalse(root.exists())

    def test_standalone_skill_git_import_and_reviewed_copy_at_deep_absolute_path(self):
        def units(path):
            return len(str(path).encode("utf-16-le")) // 2

        reference = "references/" + "chapter-" + "q"*35 + ".md"
        files = {"SKILL.md":f"# Local fixture\n\nSee ./{reference} for a harmless note.\n".encode(),
                 reference:b"# Fixture reference\n\nRead only.\n"}
        manifest = {**self.manifest,"id":"deep-doc","resources":list(files)}
        short = self.root/"short"
        short.mkdir()
        deep = self.root/"deep"
        while units(deep/reference) < 278:
            deep /= "ordinary-component-with-no-special-flags"
        self.assertGreater(units(deep/reference),260)

        for name, raw in files.items():
            path = short/name
            path.parent.mkdir(parents=True,exist_ok=True)
            path.write_bytes(raw)

        env = {**os.environ,"GIT_CONFIG_NOSYSTEM":"1","GIT_CONFIG_GLOBAL":str(self.root/"no-global-config")}
        def git(*args):
            reply = subprocess.run(["git","-c","core.longpaths=true","-c","core.autocrlf=false",
                "-C",str(short),*args],cwd=self.root,env=env,stdin=subprocess.DEVNULL,capture_output=True,timeout=15)
            self.assertEqual(reply.returncode,0,"git-fixture-"+args[0])

        git("init","-q","--template=")
        git("add","--","SKILL.md",reference)
        # Materialize from the exact staged Git inventory, not a second
        # Python-generated deep source. No global Git settings are changed.
        git("checkout-index","--all","--prefix="+deep.as_posix()+"/")
        self.assertEqual({name:(deep/name).read_bytes() for name in files},files)

        self.source = short
        inspected = self.invoke(manifest)["result"]
        self.assertEqual(inspected["resourceCount"],2)
        self.source = deep
        self.assertEqual(self.invoke(manifest)["result"],inspected)
        digest = inspected["digest"]

        author = Principal("author",frozenset({"skill.propose@skills/project"}))
        reviewer = Principal("reviewer",frozenset({"skill.review@skills/project"}))
        operator = Principal("operator",frozenset({"skill.promote@skills/project","skill.inspect@skills/project"}))
        host = Principal("host",frozenset({"skill.pin@skills/project","skill.load@skills/project","skill.use@run/deep"}))
        self.assertEqual(self.invoke(manifest,expected=digest)["result"]["status"],"REGISTERED_ONLY")
        self.assertEqual(self.registry.catalog(operator,"project"),[])
        with self.assertRaisesRegex(Rejected,"SKILL_NOT_INSTALLED"):
            self.registry.pin(host,"project","deep","deep-doc",runtime="codex")
        candidate = self.registry.propose(author,"project","deep-doc",digest,suite_digest="1"*64,objective="Harmless file fixture")
        self.registry.review(reviewer,"project",candidate,suite_digest="1"*64,result_digest="2"*64,
                             candidate_digest=digest,baseline_digest=None,passed=True)
        self.registry.promote(operator,"project",candidate)
        pin = self.registry.pin(host,"project","deep","deep-doc",runtime="codex")
        self.assertEqual(pin.digest,digest)
        for scratch in (self.root,deep):
            with self.registry.stage_document_skill(host,pin,scratch=scratch) as staged:
                self.assertEqual(staged.binding.digest,digest)
                materialized = staged.entry.parent
                if scratch==deep:
                    self.assertGreater(units(materialized/reference),260)
                self.assertEqual({name:(materialized/name).read_bytes() for name in files},files)
            self.assertFalse(materialized.exists())

    def test_rejects_linked_and_non_document_resource(self):
        (self.source / "template.md").unlink()
        try:
            (self.source / "template.md").symlink_to(self.root / "outside.txt")
        except (OSError, NotImplementedError):
            self.skipTest("symbolic link creation unavailable on this host")
        (self.root / "outside.txt").write_bytes(b"not selected")
        self.assertEqual(self.invoke(self.manifest)["error"],"SKILL_IMPORT_UNSAFE_PATH")
        (self.source / "template.md").unlink()
        (self.source / "template.md").write_bytes(b"#! do not run")
        self.assertEqual(self.invoke(self.manifest)["error"],"SKILL_DOCUMENT_ONLY")

    def test_status_observes_registry_selection_and_integrity_without_source_files(self):
        inspected = self.invoke(self.manifest)["result"]
        digest = inspected["digest"]
        self.assertTrue(self.invoke(self.manifest,expected=digest)["ok"])
        (self.source / "template.md").unlink()

        def status(scope="project"):
            proc = subprocess.run([sys.executable,"-B","-E","-s","-X","utf8","-m","dreaming_slp.skill_import",
                                   "status","--data",str(self.data),"--scope",scope,"--expected-digest",digest],
                                  cwd=self.stage/"runtime",capture_output=True,timeout=15)
            self.assertIn(proc.returncode,(0,2),proc.stderr.decode(errors="replace"))
            return json.loads(proc.stdout)

        author = Principal("author",frozenset({"skill.propose@skills/project"}))
        reviewer = Principal("reviewer",frozenset({"skill.review@skills/project"}))
        operator = Principal("operator",frozenset({"skill.promote@skills/project","skill.revoke@skills/project"}))
        record = status()["result"]
        self.assertEqual(record,{"skillId":"local-doc","version":"1.0.0","digest":digest,"status":"REGISTERED",
                                 "selectedDefault":False,"packageIntegrity":"VERIFIED","nativeLoad":"NOT_TESTED"})
        self.assertEqual(status("other")["error"],"SKILL_PACKAGE_MISSING")
        with self.store.transaction() as writer:
            writer.execute("UPDATE skill_versions SET revoked=1 WHERE scope='project' AND digest=?",(digest,))
            self.assertEqual(status()["result"],record)
            writer.rollback()
        proposal = self.registry.propose(author,"project","local-doc",digest,suite_digest="1"*64,objective="fixture")
        self.registry.review(reviewer,"project",proposal,suite_digest="1"*64,result_digest="2"*64,
                             candidate_digest=digest,baseline_digest=None,passed=True)
        self.registry.promote(operator,"project",proposal)
        self.assertEqual(status()["result"],{**record,"status":"ACTIVE","selectedDefault":True})
        with self.store.transaction() as db:
            db.execute("UPDATE skill_files SET content=? WHERE scope=? AND digest=? AND path=?",
                       (b"changed", "project", digest, "template.md"))
        self.assertEqual(status()["error"],"SKILL_INTEGRITY")
        self.registry.revoke(operator,"project","local-doc",digest,reason="fixture withdrawn")
        self.assertEqual(status()["result"],{**record,"status":"REVOKED","selectedDefault":True,
                                             "packageIntegrity":"NOT_CHECKED"})


    def test_status_does_not_create_skill_schema_or_follow_database_sidecar_links(self):
        data = self.root/"fresh-data"
        data.mkdir()
        db_path = data/"dreaming-slp.sqlite"
        Store(db_path)
        before = db_path.read_bytes()
        command = [sys.executable,"-B","-E","-s","-X","utf8","-m","dreaming_slp.skill_import",
                   "status","--data",str(data),"--scope","project","--expected-digest","a"*64]

        def status():
            proc = subprocess.run(command,cwd=self.stage/"runtime",capture_output=True,timeout=8)
            self.assertEqual((proc.returncode,proc.stderr),(2,b""))
            return json.loads(proc.stdout)

        self.assertEqual(status(),{"ok":False,"error":"SKILL_STORE_UNAVAILABLE"})
        self.assertEqual(db_path.read_bytes(),before)
        sidecar = db_path.with_name(db_path.name+"-journal")
        sentinel = self.root/"fixture-sentinel"
        sentinel.write_bytes(b"not a journal")
        try:
            os.link(sentinel,sidecar)
        except OSError:
            self.skipTest("hardlink creation unavailable on this host")
        self.assertEqual(status(),{"ok":False,"error":"SKILL_STORE_UNAVAILABLE"})
        self.assertEqual(sentinel.read_bytes(),b"not a journal")
        self.assertEqual(db_path.read_bytes(),before)


    def test_registration_rejects_restored_store_between_inventory_and_publish(self):
        from dreaming_slp import skill_import

        digest = self.invoke(self.manifest)["result"]["digest"]
        original = skill_import._read
        rotates = []

        def read_and_rotate(*args):
            value = original(*args)
            if not rotates:
                rotates.append(Store(self.data/"dreaming-slp.sqlite").rotate_restored_instance(
                    Principal("fixture-restorer",frozenset({"checkpoint.restore@system"}))))
            return value

        argv = ["skill_import","register","--source-dir",str(self.source),"--data",str(self.data),
                "--scope","project","--expected-digest",digest]
        stdin = SimpleNamespace(buffer=BytesIO(json.dumps(self.manifest).encode()))
        stream = StringIO()
        with (patch.object(sys,"argv",argv), patch.object(sys,"stdin",stdin),
              patch.object(skill_import,"_read",side_effect=read_and_rotate), redirect_stdout(stream)):
            self.assertEqual(skill_import.main(),2)
        self.assertEqual(json.loads(stream.getvalue()),{"ok":False,"error":"STORE_INSTANCE_CHANGED"})
        self.assertEqual(len(rotates),1)
        with self.store.read_snapshot() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM skill_versions").fetchone()[0],0)
