"""Test normal Orca folder installation inside one disposable CI profile."""
import re
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import BadZipFile

from .export_orca_preview import export
from .verify_orca_preview import _verified_archive

from .probe_orca_dev_worker import (CAPABILITIES, KEY, STAGE_SHA, _approved_asset, _bundled_inventory,
                                    _fingerprint, _ok, _rpc)
from .probe_orca_windows_worker import _stock_reference
from .stage_orca import stage
from .verify_worker_install import StageVerificationError, _snapshot

PASS = "CI_LOCAL_FOLDER_PLUGIN_INSTALLED"


def grants_match(caps):
    return (isinstance(caps, list) and len(caps) == len(CAPABILITIES)
            and all(isinstance(cap, dict) and isinstance(cap.get("kind"), str) for cap in caps)
            and {cap["kind"] for cap in caps} == CAPABILITIES)


def fixture_approval(reply):
    fingerprint = _fingerprint(reply)
    info = (reply[1].get("error") or {}).get("data") or {}
    grants = info.get("grants") or {}
    if (fingerprint and re.fullmatch(r"ap1-[a-f0-9]{32}",fingerprint)
            and info.get("pluginKey") == KEY and info.get("version") == "0.1.0" and info.get("isDev") is False
            and grants.get("execution") == "trusted-worker" and grants_match(grants.get("capabilities"))):
        return fingerprint
    return None


def valid_installed(row, content):
    if not isinstance(row, dict):
        return False
    source, caps, panels = row.get("source"), row.get("capabilities"), row.get("panels")
    return (row.get("pluginKey") == KEY and row.get("version") == "0.1.0"
            and row.get("execution") == "trusted-worker" and row.get("isDev") is False
            and row.get("bundled") is False and row.get("hasWorker") is True
            and row.get("needsReconsent") is False and row.get("status") in {"idle", "running"}
            and isinstance(source, dict) and source.get("kind") == "local-path"
            and source.get("contentHash") == content
            and grants_match(caps)
            and isinstance(panels, list) and len(panels) == 1 and isinstance(panels[0], dict)
            and panels[0].get("id") == "slp-control")


def _stage_verified_preview(temp, folder, data):
    # This is disposable CI, not a general archive installer. Only bytes
    # already checked against the package allowlist reach the owned folder.
    with TemporaryDirectory(prefix="preview-roundtrip-",dir=temp) as scratch:
        root = Path(scratch).resolve(strict=True)
        source, archive = root/"stage", root/"preview.zip"
        stage(source,data,Path(sys.executable).resolve(strict=True))
        receipt = export(source,archive)
        files, verified = _verified_archive(archive,receipt["zipSha256"])
        if verified["stageSha256"]!=STAGE_SHA or receipt["stageSha256"]!=STAGE_SHA:
            raise StageVerificationError("PREVIEW_STAGE_PIN_MISMATCH")
        folder.mkdir()
        for relative, content in files.items():
            target = folder/relative
            target.parent.mkdir(parents=True,exist_ok=True)
            with target.open("xb") as handle:
                handle.write(content)
        if _snapshot(folder)[1]!=STAGE_SHA:
            raise StageVerificationError("PREVIEW_FOLDER_PIN_MISMATCH")


def inspect_folder_install(cli, env, temp):
    phase = "PROFILE"
    try:
        profile = temp / "primary" / "profile"
        if env.get("ORCA_USER_DATA_PATH") != str(profile) or profile.resolve(strict=True) != profile:
            return "FOLDER_INSTALL_PROFILE_UNCONFIRMED"
        data, folder = temp / "folder-install-data", temp / "folder-install-plugin"
        data.mkdir()
        phase = "PREVIEW"
        _stage_verified_preview(temp,folder,data)
        phase = "PROFILE"
        stock = _stock_reference(cli, env)

        def inventory():
            return _ok(_rpc(cli, env, "plugin", "list")).get("plugins")

        if stock is None or not _bundled_inventory(inventory(),stock):
            return "FOLDER_INSTALL_PROFILE_NOT_EMPTY"
        system = _ok(_rpc(cli, env, "plugin", "system", "on"))
        if system.get("enabled") is not True or not _bundled_inventory(system.get("plugins"),stock):
            return "FOLDER_INSTALL_SYSTEM_UNCONFIRMED"

        phase = "CONTENT"
        info = _ok(_rpc(cli, env, "plugin", "inspect", str(folder), local=False))
        expected = info.get("contentHash")
        def exact_content():
            return (_snapshot(folder)[1] == STAGE_SHA and isinstance(expected,str)
                    and re.fullmatch(r"[a-f0-9]{64}",expected)
                    and _approved_asset(_ok(_rpc(cli,env,"plugin","inspect",str(folder),local=False)),
                                        folder,reference=(expected,expected)))
        if not exact_content():
            return "FOLDER_INSTALL_CONTENT_MISMATCH"

        install = ("plugin","install",str(folder))
        phase = "APPROVAL"
        challenge = fixture_approval(_rpc(cli,env,*install))
        if not challenge or not _bundled_inventory(inventory(),stock):
            return "FOLDER_INSTALL_CHALLENGE_UNCONFIRMED"
        # Negative control with the literal shape preserved; never forward a
        # command printed by Orca or increase the granted capabilities.
        altered = challenge[:-1] + ("0" if challenge[-1] != "0" else "1")
        code, envelope = _rpc(cli,env,*install,"--approve",altered)
        if (code != 3 or envelope.get("ok") is not False or
                (envelope.get("error") or {}).get("code") != "approval_stale"
                or not _bundled_inventory(inventory(),stock) or not exact_content()):
            return "FOLDER_INSTALL_STALE_APPROVAL_UNCONFIRMED"

        phase = "INSTALL"
        receipt = _ok(_rpc(cli,env,*install,"--approve",challenge))
        if receipt.get("pluginKey") != KEY or not valid_installed(receipt.get("plugin"), expected):
            return "FOLDER_INSTALL_RECEIPT_UNCONFIRMED"
        phase = "INVENTORY"
        rows = inventory()
        if not isinstance(rows,list) or any(not isinstance(row,dict) for row in rows):
            return "FOLDER_INSTALL_INVENTORY_UNCONFIRMED"
        own = [row for row in rows if row.get("pluginKey") == KEY]
        others = [row for row in rows if row.get("pluginKey") != KEY]
        if (len(own) != 1 or not valid_installed(own[0],expected)
                or not _bundled_inventory(others,stock) or not exact_content()):
            return "FOLDER_INSTALL_INVENTORY_UNCONFIRMED"
        return PASS
    except (OSError, TypeError, ValueError, AttributeError, subprocess.SubprocessError, StageVerificationError, BadZipFile):
        return "FOLDER_INSTALL_" + phase + "_FAILED"
