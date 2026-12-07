"""Round-trip a scoped worktree snapshot with the copied Orca package runtime."""
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from dreaming_slp.kernel import Kernel
from dreaming_slp.runbox import Runbox
from dreaming_slp.store import Principal, Store
from scripts.stage_orca import stage


_CAPTURE = r"""
import json,sys
from pathlib import Path
from dreaming_slp.kernel import Kernel
from dreaming_slp.runbox import Runbox
from dreaming_slp.store import Principal, Rejected, Store
from dreaming_slp.worktree_changes import capture_task_snapshot

root, stage_root = map(Path,sys.argv[1:3])
import dreaming_slp.worktree_changes as source
assert Path(source.__file__).resolve().is_relative_to(stage_root)
store = Store(root/"db.sqlite",initialize=False)
box = Runbox(root/"local-repo",root/"boxes-original")
owner = Principal("human", frozenset({"WorktreeSnapshot@run/left", "read@run/left"}))
snap = store.snapshot(owner,"run/left",include_instance=True)
selection = {key:snap[key] for key in ("generation","sequence","storeInstance")}
selection["attempt"] = 1
for actor, run, select, expected in (
    (owner,"right",selection,"SCOPE_DENIED"),
    (Principal("foreign",owner.grants),"left",selection,"SCOPE_DENIED"),
    (owner,"left",{**selection,"sequence":selection["sequence"]-1},"STALE_WORKTREE_READ"),
    (owner,"left",{**selection,"storeInstance":"0"*32},"STORE_INSTANCE_CHANGED"),
):
    try:
        capture_task_snapshot(store,actor,run,"same",box,selection=select)
    except Rejected as e:
        assert str(e) == expected, str(e)
    else:
        raise AssertionError("unverified snapshot")
class ChangedDuringCapture:
    @staticmethod
    def snapshot(key):
        payload = box.snapshot(key)
        lead = Principal("lead-left",frozenset({"AddTask@run/left"}))
        Kernel(store).command(lead,"left","AddTask",{"version": selection["sequence"], "generation": 1,
            "key":"later","payload":{"taskId":"later","criteria":["fixture"],
            "contract":{"goal":"test","scope":"temporary","output":"receipt"}}})
        return payload

try:
    capture_task_snapshot(store,owner,"left","same",ChangedDuringCapture(),selection=selection)
except Rejected as e:
    assert str(e) == "STALE_WORKTREE_READ"
else:
    raise AssertionError("a superseded selection returned bytes")
selection["sequence"] = store.snapshot(owner,"run/left")["sequence"]
manifest = capture_task_snapshot(store,owner,"left","same",box,selection=selection)
with (root/"fixture-manifest.json").open("x",encoding="utf-8") as out:
    json.dump(manifest,out,ensure_ascii=False,sort_keys=True)
print("CAPTURED")
"""

_RESTORE = r"""
import json,sys
from pathlib import Path
from dreaming_slp.runbox import Runbox, RunboxError

root, stage_root = map(Path,sys.argv[1:3])
import dreaming_slp.runbox as source
assert Path(source.__file__).resolve().is_relative_to(stage_root)
manifest = json.loads((root/"fixture-manifest.json").read_text(encoding="utf-8"))
box = Runbox(root/"local-repo",root/"boxes-restored")
tampered = json.loads(json.dumps(manifest))
entry = next(row for row in tampered["entries"] if "sha256" in row)
entry["sha256"] = "0"*64
try:
    box.restore("bad",tampered)
except RunboxError as e:
    assert str(e) == "CHECKSUM_MISMATCH", str(e)
else:
    raise AssertionError("bad manifest restored")
assert not (box.root/"bad").exists()
box.restore("rehearsal",manifest)
assert box.snapshot("rehearsal") == manifest
print("RESTORED")
"""


class PackagedWorktreeSnapshotTests(unittest.TestCase):
    def test_packaged_scoped_capture_survives_process_restart_and_restores_bytes(self):
        with TemporaryDirectory(prefix="Dữ liệu thử ") as temp:
            root = Path(temp).resolve()
            repo, data, plugin = (root / name for name in ("local-repo","private-data","Gói Orca thử"))
            repo.mkdir()
            data.mkdir()
            hooks = root / "no-hooks"
            hooks.mkdir()

            def git(*args):
                return subprocess.run(["git","-c","core.autocrlf=false","-c",
                                       f"core.hooksPath={hooks.as_posix()}",*args],cwd=repo,
                                      capture_output=True,check=True,timeout=20).stdout

            git("init","--quiet")
            (repo/"keep.txt").write_bytes(b"base\n")
            (repo/"remove.txt").write_bytes(b"base\n")
            git("add","--","keep.txt","remove.txt")
            git("-c","user.name=Fixture","-c","user.email=fixture@example.invalid",
                "-c","commit.gpgsign=false","commit","--quiet","-m","Fixture")
            commit = git("rev-parse","HEAD").decode().strip()
            box = Runbox(repo,root/"boxes-original")
            left = box.allocate("fixture-left",commit)
            right = box.allocate("fixture-right",commit)
            (left/"keep.txt").write_bytes(b"left edit\n")
            (left/"remove.txt").unlink()
            (left/"nhật ký.bin").write_bytes(b"\x00\x98")
            (right/"keep.txt").write_bytes(b"right edit\n")
            (right/"neighbor.txt").write_bytes(b"not left\n")
            (left.parent/"data"/"state.bin").write_bytes(b"runtime only")
            (repo/"keep.txt").write_bytes(b"base owner edit\n")
            base_status = git("status","--porcelain")

            kernel = Kernel(Store(root/"db.sqlite"))
            for run, who in (("left","human"),("right","other-owner")):
                for sequence, subject, operation, payload in (
                    (0,who,"CreateRun",dict(lead=f"lead-{run}",supervisor=f"sup-{run}",objective="fixture")),
                    (1,f"lead-{run}","AddTask",dict(taskId="same",criteria=["fixture"],
                        contract=dict(goal="test",scope="temporary",output="receipt"))),
                    (2,f"lead-{run}","Assign",dict(taskId="same",peer=f"peer-{run}",reviewer="review",
                        worktree=f"fixture-{run}")),
                ):
                    principal = Principal(subject,frozenset({f"{operation}@run/{run}"}))
                    kernel.command(principal,run,operation,dict(version=sequence,generation=1,
                                                               key=str(sequence),payload=payload))
            stage(plugin,data,Path(sys.executable))
            runtime = plugin/"runtime"
            for program, expected in ((_CAPTURE,b"CAPTURED"),(_RESTORE,b"RESTORED")):
                receipt = subprocess.run([sys.executable,"-B","-E","-s","-X","utf8","-c",program,
                                          str(root),str(runtime)],cwd=runtime,capture_output=True,timeout=45)
                self.assertEqual((receipt.returncode,receipt.stderr,receipt.stdout.strip()),
                                 (0,b"",expected))
            restored = root/"boxes-restored"/"rehearsal"/"work"
            self.assertEqual(sha256((restored/"keep.txt").read_bytes()).digest(),
                             sha256(b"left edit\n").digest())
            self.assertEqual((restored/"nhật ký.bin").read_bytes(),b"\x00\x98")
            for omitted in ("remove.txt","neighbor.txt","state.bin"):
                self.assertFalse((restored/omitted).exists())
            self.assertEqual((right/"keep.txt").read_bytes(),b"right edit\n")
            self.assertEqual((repo/"keep.txt").read_bytes(),b"base owner edit\n")
            self.assertEqual(git("status","--porcelain"),base_status)
            self.assertEqual((left.parent/"data"/"state.bin").read_bytes(),b"runtime only")
