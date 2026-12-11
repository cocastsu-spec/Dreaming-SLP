"""Stage a self-contained Orca test-plugin directory without touching Orca profiles."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
HOST_TOOLS = ('read_local_quota.py', 'run_local_schedule.py')
PLUGIN_FILES = ("orca-plugin.json", "worker/main.mjs", "worker/paseo-native.mjs",
                "worker/lead-focus.mjs", "worker/lead-workspace.mjs", "worker/lead-launch-adapter.mjs", "worker/lead-launch-readback.mjs", "src/panel.tsx", "src/activity.mjs", "src/task-draft.mjs")
RUNTIME_FILES = ("__init__.py", "a2a.py", "accounts.py", "acp.py", "automation.py", "bot_handoff.py", "bots.py", "bridge.py", "browser.py",
                 "browser_form_permits.py", "browser_loopback_form.py", "checkpoint_admin.py", "checkpoints.py", "cockpit.py", "connectors.py", "dispatch.py", "effects.py",
                 "evaluation.py", "file_identity.py", "kernel.py", "legacy.py", "mcp.py", "memory.py", "memory_admin.py", "migration.py", "model_catalog.py", "native_probe.py", "native_registry.py", "orca_launches.py", "paseo.py", "playwright_adapter.py", "plugins.py",
                 "providers.py", "quota_preview.py", "remote.py", "role_profiles.py", "runbox.py", "runtime.py", "skill_import.py", "skills.py", "store.py", "t3_transport.py", "webhook_ingress.py", "worktree_changes.py")


def stage(destination, data, python):
    destination = destination.resolve()
    data = data.resolve()
    python = python.resolve(strict=True)
    if not python.is_file():
        raise ValueError("Python executable must be a file")
    if destination.exists():
        raise FileExistsError("staging destination already exists")
    if not data.is_dir():
        raise ValueError("an existing private data directory is required")
    if data == destination or data.is_relative_to(destination) or destination.is_relative_to(data):
        raise ValueError("plugin and private data must use separate directories")
    if not destination.parent.is_dir():
        raise ValueError("an existing staging parent is required")
    with TemporaryDirectory(prefix=".dreaming-stage-", dir=destination.parent) as work:
        plugin = Path(work) / "plugin"
        plugin.mkdir()
        manifest = {}
        for src, relative in [
            *((ROOT / "orca" / name, name) for name in PLUGIN_FILES),
            *((ROOT / "dreaming_slp" / name, "runtime/dreaming_slp/" + name) for name in RUNTIME_FILES),
            *((ROOT / "scripts" / name, "runtime/scripts/" + name) for name in HOST_TOOLS),
        ]:
            target = plugin / relative
            target.parent.mkdir(exist_ok=True, parents=True)
            shutil.copyfile(src, target)
            manifest[relative] = sha256(target.read_bytes()).hexdigest()
        # Preserve exact UTF-8/LF bytes on every host for reproducible ZIPs.
        inventory = (json.dumps(manifest, sort_keys=True, indent=2) + "\n").encode("utf-8")
        (plugin / "package-sha256.json").write_bytes(inventory)
        # Refuse replacement and keep private runtime configuration outside public source.
        destination.mkdir()
        try:
            for item in plugin.iterdir():
                item.rename(destination / item.name)
        except OSError:
            raise RuntimeError("partial staging directory retained for inspection; choose a fresh path")
    return {"plugin": str(destination), "mode": "staged_not_installed",
            "environment": {"DREAMING_SLP_SOURCE": str(destination / "runtime"),
                            "DREAMING_SLP_PYTHON": str(python), "DREAMING_SLP_DATA": str(data)}}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dest", required=True, type=Path)
    parser.add_argument("--data", required=True, type=Path)
    parser.add_argument("--python", default=Path(sys.executable), type=Path)
    opts = parser.parse_args()
    try:
        print(json.dumps(stage(opts.dest, opts.data, opts.python), ensure_ascii=False))
    except (ValueError, OSError, RuntimeError) as exc:
        parser.exit(2, str(exc) + "\n")


if __name__ == "__main__":
    main()
