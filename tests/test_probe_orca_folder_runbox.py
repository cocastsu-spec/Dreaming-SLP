import json
import os
from hashlib import sha256
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from scripts import probe_orca_folder_runbox as probe


class InstalledRunboxProbeTests(unittest.TestCase):
    def test_runbox_controls_verify_persisted_path_and_binding_without_git_mutation(self):
        for mode, expected, saves, restarts in (
            ("success", probe.PASS, 1, 1),
            ("pending", probe.PASS, 1, 1),
            ("already configured", "RUNBOX_SETUP_SETTINGS_UNCONFIRMED", 0, 0),
            ("wrong saved path", "RUNBOX_SETUP_SETTINGS_READBACK_MISMATCH", 1, 0),
            ("wrong binding", "RUNBOX_SETUP_BINDING_ABSENT_AFTER_REFRESH", 1, 1),
            ("no activation", "RUNBOX_SETUP_BINDING_ABSENT_AFTER_REFRESH", 1, 1),
            ("restart refresh failed", "RUNBOX_SETUP_RESTART_ACTION_1_CONTROL_NOT_FOUND", 1, 1),
        ):
            with self.subTest(mode=mode), TemporaryDirectory() as folder:
                temp = Path(folder).resolve()
                profile = temp / "primary" / "profile"
                settings = profile / "plugins-data" / probe.KEY / "settings.json"
                settings.parent.mkdir(parents=True)
                baseline = {"runtimePython": str(Path(sys.executable).resolve(strict=True))}
                if mode == "already configured":
                    baseline["runboxRepository"] = "other trusted setting"
                settings.write_text(json.dumps(baseline), encoding="utf-8")
                env = {**os.environ, "ORCA_USER_DATA_PATH": str(profile)}
                repo = temp / "Kho Git thử" / "repo"

                def capture(image, actions):
                    if image.name == "private-runbox-restart.png":
                        self.assertEqual(actions, [{"press": {"text": "Tải lại"}}])
                        if mode not in {"no activation", "restart refresh failed"}:
                            key = str(repo).lower() if os.name == "nt" else str(repo)
                            digest = "0" * 64 if mode == "wrong binding" else sha256(key.encode("utf-8")).hexdigest()
                            (profile / "dreaming-slp-runtime-v1" / ("runbox-" + digest)).mkdir()
                    elif actions:
                        self.assertEqual(actions, [
                            {"press": {"text": "Tải lại"}},
                            {"type": {"label": "Đường dẫn kho Git cho Runbox"}, "text": str(repo)},
                            {"press": {"text": "Dùng kho Git này"}},
                        ])
                        saved = str(repo) if mode != "wrong saved path" else str(temp)
                        settings.write_text(json.dumps({**baseline, "runboxRepository": saved}), encoding="utf-8")
                    return None

                def restart(*args):
                    self.assertEqual(args, ("cli", env, "plugin", "restart", probe.KEY))
                    (profile / "dreaming-slp-runtime-v1").mkdir()
                    return 0, {"ok": True, "result": {"pluginKey": probe.KEY,
                            "plugin": {"pluginKey": probe.KEY, "isDev": False, "hasWorker": True}}}

                def verdict(reply, image, count):
                    if mode == "restart refresh failed" and count == 1:
                        return "ACTION_1_CONTROL_NOT_FOUND"
                    return "REQUESTS_PENDING" if mode == "pending" else None

                shoot = Mock(side_effect=capture)
                with patch.object(probe, "_rpc", side_effect=restart) as rpc, \
                        patch.object(probe, "_panel_result", return_value=True), \
                        patch.object(probe, "shot_issue", side_effect=verdict):
                    observed = probe.inspect_runbox_setup("cli", env, temp, prepare=lambda: True, capture=shoot)
                self.assertEqual(observed, expected)
                self.assertEqual(sum(bool(call.args[1]) and len(call.args[1]) == 3 for call in shoot.call_args_list), saves)
                self.assertEqual(rpc.call_count, restarts)
                if saves:
                    self.assertEqual(probe._git(repo, env, "status", "--porcelain"), b"")
