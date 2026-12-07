from hashlib import sha256
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest

from scripts.recover_candidate import RecoveryRejected, recover


@unittest.skipUnless(shutil.which("git"),"Git required")
class RecoveryTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory(prefix="Bản sao ")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.repo = self.root/"source"
        self.repo.mkdir()
        self.git = Path(shutil.which("git")).resolve()
        self.bundle = self.root/"history.bundle"
        self.call(self.repo,"init","--quiet","--initial-branch=dots/cross-platform")
        (self.repo/"Tệp.txt").write_bytes(b"source\n")
        self.call(self.repo,"add","--all")
        self.call(self.repo,"-c","user.name=Fixture","-c","user.email=f@example.invalid",
                  "-c","commit.gpgsign=false","commit","--quiet","-m","fixture")
        self.commit = self.call(self.repo,"rev-parse","HEAD").strip().decode("ascii")
        self.call(self.repo,"bundle","create",str(self.bundle),"dots/cross-platform")
        self.digest = sha256(self.bundle.read_bytes()).hexdigest()
        self.target = self.root/"Đích thử"

    def call(self,cwd,*args):
        return subprocess.check_output([str(self.git),"-C",str(cwd),*args],stderr=subprocess.DEVNULL)

    def test_real_bundle_checkout_has_exact_branch_and_no_remote(self):
        out = recover(self.bundle,self.target,self.commit,self.digest,self.git)
        self.assertEqual(out,{"status":"RECOVERED_LOCAL_ONLY","candidate":self.commit,
                              "branch":"dots/cross-platform","remoteConfigured":False})
        self.assertEqual((self.target/"Tệp.txt").read_bytes(),b"source\n")
        self.assertEqual(self.call(self.target,"for-each-ref","--format=%(refname)").splitlines(),
                         [b"refs/heads/dots/cross-platform"])
        self.assertEqual(self.call(self.target,"remote"),b"")
        with self.assertRaisesRegex(RecoveryRejected,"^DESTINATION_EXISTS$"):
            recover(self.bundle,self.target,self.commit,self.digest,self.git)
        self.assertEqual(self.call(self.target,"status","--porcelain=v1"),b"")

    def test_bad_digest_or_wrong_candidate_never_creates_destination(self):
        for candidate,digest,reason in ((self.commit,"0"*64,"BUNDLE_DIGEST_MISMATCH"),
                                         ("0"*40,self.digest,"BUNDLE_REF_MISMATCH")):
            with self.subTest(reason=reason), self.assertRaisesRegex(RecoveryRejected,f"^{reason}$"):
                recover(self.bundle,self.target,candidate,digest,self.git)
            self.assertFalse(self.target.exists())
