from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest


class StageTests(unittest.TestCase):
    def test_windows_ci_scratch_option_is_declared(self):
        # Portable contract check only. The Windows job executes the real script.
        root = Path(__file__).resolve().parents[1]
        script = (root / "scripts/stage_orca_windows.ps1").read_text(encoding="utf-8")
        workflow = (root / ".github/workflows/check.yml").read_text(encoding="utf-8")
        bound = re.findall(r"\$PSBoundParameters\.ContainsKey\('([A-Za-z]+)'\)", script)
        params = re.search(r"(?ms)^param\(\n(.*?)^\)$", script)
        self.assertIsNotNone(params)
        declared = set(re.findall(r"\[[a-z]+\]\s*\$(\w+)", params.group(1)))
        self.assertIn("ScratchRoot", declared)
        self.assertIn("ScratchRoot", bound)
        self.assertLessEqual(set(bound), declared)
        self.assertLess(script.index("'--extracted', $candidateSource"),script.index("$phase = 'packageStage'"))
        self.assertIn("$receipt.extractedGitBlobs -cne 'MATCHED'",workflow)
        self.assertIn("-ScratchRoot $scratch", workflow)
        self.assertIn("$receipt.scratchRootMode -cne 'EXPLICIT'", workflow)

    def test_windows_archive_overrides_line_endings_for_that_command_only(self):
        script = (Path(__file__).resolve().parents[1] / "scripts/stage_orca_windows.ps1").read_text("utf-8")
        export = re.search(r"(?s)\$archiveResult = Invoke-Tool \$gitExe @\((.*?)\)", script)
        self.assertIsNotNone(export)
        argv = re.findall(r"'([^']+)'", export.group(1))
        self.assertEqual(argv[:5], ["-c","core.autocrlf=false","-c","core.eol=lf","--no-replace-objects"])
        self.assertIn("archive", argv)
        self.assertNotIn("config", argv)

    def test_stage_allowlist_and_real_bridge_from_packaged_copy(self):
        with tempfile.TemporaryDirectory(prefix="Dreaming-Gói-") as folder:
            root = Path(folder)
            plugin, data = root / "plugin", root / "private"
            data.mkdir()
            (data / "private.txt").write_text("internal fixture", encoding="utf-8")
            args = [sys.executable, "-X", "utf8", "scripts/stage_orca.py", "--dest", str(plugin), "--data", str(data)]
            completed = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", check=True)
            info = json.loads(completed.stdout)
            self.assertEqual(info["mode"], "staged_not_installed")
            inventory = (plugin / "package-sha256.json").read_bytes()
            manifest = json.loads(inventory)
            self.assertEqual(inventory, (json.dumps(manifest,sort_keys=True,indent=2)+"\n").encode("utf-8"))
            self.assertIn("worker/lead-focus.mjs", manifest)
            self.assertIn("runtime/dreaming_slp/browser_form_permits.py", manifest)
            self.assertIn("runtime/dreaming_slp/browser_loopback_form.py", manifest)
            opt_in = subprocess.run([sys.executable,"-B","-E","-s","-c",
                "from dreaming_slp.browser_loopback_form import LoopbackFormBrowser; "
                "from dreaming_slp.runtime import LocalRuntime; "
                "print(LoopbackFormBrowser.__name__)"],
                cwd=plugin/"runtime",capture_output=True,check=True)
            self.assertEqual(opt_in.stdout.strip(),b"LoopbackFormBrowser")
            self.assertEqual(set(manifest) | {"package-sha256.json"},
                             {p.relative_to(plugin).as_posix() for p in plugin.rglob("*") if p.is_file()})
            self.assertTrue(all(sha256((plugin / p).read_bytes()).hexdigest() == checksum
                                for p, checksum in manifest.items()))
            handshake = subprocess.run([sys.executable, "-B", "-E", "-s", "-m", "dreaming_slp.bridge", "--protocol-info"],
                                       cwd=info["environment"]["DREAMING_SLP_SOURCE"], capture_output=True, check=True)
            self.assertEqual(json.loads(handshake.stdout), {"component": "dreaming-slp-bridge", "schemaVersion": 1})
            self.assertEqual({p.name for p in data.iterdir()}, {"private.txt"})
            out = subprocess.run([sys.executable, "-B", "-m", "dreaming_slp.bridge", "--data", str(data),
                                  "--subject", "human", "--grant", "read@run/R"],
                                 cwd=info["environment"]["DREAMING_SLP_SOURCE"], input=b'{"schemaVersion":1,"stream":"run/R","operation":"Snapshot","body":{}}\n',
                                 capture_output=True, check=True)
            self.assertEqual(json.loads(out.stdout)["error"], "NOT_FOUND")
            self.assertEqual(subprocess.run(args, capture_output=True).returncode, 2)
