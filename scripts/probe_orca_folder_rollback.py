"""Rehearse same-schema package replacement in a disposable installed Orca profile."""
from hashlib import sha256
import json
import re
import shutil
import sqlite3
import subprocess
import time

from dreaming_slp.store import Rejected, Store
from .check_panel_task_proof import UUID
from .probe_orca_dev_worker import KEY, STAGE_SHA, _fingerprint, _ok, _rpc
from .probe_orca_folder_bot_schedule import NAMES, READY, setup_bots
from .probe_orca_folder_install import grants_match, valid_installed
from .probe_orca_folder_task import plugin_data
from .probe_orca_panel_task import shot_issue
from .verify_worker_install import StageVerificationError, _snapshot

PASS = "WINDOWS_SERVER_2025_X64_INSTALLED_SAME_SCHEMA_ROLLBACK"
OLD, NEW, BAD = "0.1.0", "0.1.1", "not-semver"
EXTRA = ("Synthetic Bot created after replacement","Synthetic Bot created after rollback")
MANIFEST = "orca-plugin.json"
CHECKSUMS = "package-sha256.json"


def stage_variant(old, destination, version):
    originals, stock_hash = _snapshot(old)
    if stock_hash!=STAGE_SHA or version not in (NEW,BAD) or destination.exists():
        raise ValueError("fixture inventory")
    shutil.copytree(old,destination)
    manifest = json.loads(originals[MANIFEST])
    if manifest["version"]!=OLD:
        raise ValueError("fixture version")
    manifest["version"] = version
    changed = (json.dumps(manifest,ensure_ascii=False,indent=2)+"\n").encode()
    checksums = json.loads(originals[CHECKSUMS])
    checksums[MANIFEST] = sha256(changed).hexdigest()
    (destination/MANIFEST).write_bytes(changed)
    (destination/CHECKSUMS).write_bytes((json.dumps(checksums,sort_keys=True,indent=2)+"\n").encode())
    patched,_ = _snapshot(destination)
    if (patched[MANIFEST]!=changed or
            {key for key in originals if originals[key]!=patched[key]}!={MANIFEST,CHECKSUMS}):
        raise ValueError("unverified fixture changes")
    return patched


def inspect_replacement(cli,env,temp,*,prepare,capture):
    try:
        handoff = {}
        preflight = setup_bots(cli,env,temp,prepare=prepare,capture=capture,handoff=handoff)
        if preflight!=READY:
            return preflight
        profile = temp/"primary"/"profile"
        old = temp/"folder-install-plugin"
        invalid, new = temp/"bad-replacement",temp/"same-schema-replacement"
        bad_bytes = stage_variant(old,invalid,BAD)
        new_bytes = stage_variant(old,new,NEW)
        old_bytes, _ = _snapshot(old)
        db_path = profile/"dreaming-slp-runtime-v1"/"dreaming-slp.sqlite"
        settings = plugin_data(profile,"settings.json")
        if (not isinstance(settings,dict) or not settings.get("runtimePython") or
                not db_path.is_file() or db_path.resolve(strict=True)!=db_path):
            return "ROLLBACK_PROFILE_UNCONFIRMED"

        def data(bots, names):
            untrusted = plugin_data(profile,"storage.json") or {}
            if untrusted.get("portable.bot-create.v1") is not None or untrusted.get("portable.bots.v1")!=bots:
                return None
            store = Store(db_path,initialize=False)
            with store.read_snapshot() as db:
                rows = db.execute("SELECT id,owner,objective,budget,spent FROM bot_profiles").fetchall()
                if {row["id"]:tuple(row)[1:] for row in rows} != {
                        bot:("human",name,1,0) for bot,name in zip(bots,names)}:
                    return None
                return store.instance(db)

        def current(version,content=None):
            rows = _ok(_rpc(cli,env,"plugin","list")).get("plugins",[])
            matches = [row for row in rows if row.get("pluginKey")==KEY]
            if len(matches)!=1:
                return None
            row, = matches
            source = row.get("source") or {}
            digest = source.get("contentHash")
            if (row.get("version")!=version or not isinstance(digest,str) or
                    not re.fullmatch(r"[a-f0-9]{64}",digest) or (content is not None and digest!=content) or
                    not valid_installed({**row,"version":OLD},digest)):
                return None
            return digest

        bots = handoff["bots"]
        names = list(NAMES)
        instance = data(bots,names)
        stock = current(OLD)
        if not instance or not stock:
            return "ROLLBACK_BASELINE_UNCONFIRMED"

        code, error = _rpc(cli,env,"plugin","install",str(invalid))
        if (code==0 or error.get("ok") is not False or
                (error.get("error") or {}).get("code")!="plugin_install_failed" or
                bad_bytes!=_snapshot(invalid)[0] or current(OLD,stock)!=stock or data(bots,names)!=instance):
            return "ROLLBACK_INVALID_REPLACEMENT_NOT_ISOLATED"

        def install(path,version,frozen,prior_version,prior):
            preview = _ok(_rpc(cli,env,"plugin","inspect",str(path),local=False))
            grants = (preview.get("plugin") or {}).get("grants") or {}
            plugin = preview.get("plugin") or {}
            expected = preview.get("contentHash")
            if (preview.get("valid") is not True or preview.get("path")!=str(path) or
                    plugin.get("pluginKey")!=KEY or plugin.get("version")!=version or
                    grants.get("execution")!="trusted-worker" or not grants_match(grants.get("capabilities")) or
                    not isinstance(expected,str) or not re.fullmatch(r"[a-f0-9]{64}",expected) or expected==prior or
                    _snapshot(path)[0]!=frozen):
                return None
            action = ("plugin","install",str(path))
            offer = _rpc(cli,env,*action)
            fingerprint = _fingerprint(offer)
            asked = ((offer[1].get("error") or {}).get("data") or {})
            policy = asked.get("grants") or {}
            if (not fingerprint or asked.get("pluginKey")!=KEY or asked.get("version")!=version or
                    asked.get("isDev") is not False or policy.get("execution")!="trusted-worker" or
                    not grants_match(policy.get("capabilities")) or _snapshot(path)[0]!=frozen or
                    current(prior_version,prior)!=prior or data(bots,names)!=instance):
                return None
            receipt = _ok(_rpc(cli,env,*action,"--approve",fingerprint))
            if (receipt.get("pluginKey")!=KEY or _snapshot(path)[0]!=frozen or
                    current(version,expected)!=expected or plugin_data(profile,"settings.json")!=settings or
                    data(bots,names)!=instance):
                return None
            return expected

        def create(name, index):
            if not prepare():
                return False
            png = temp/f"private-rollback-{index}.png"
            actions = [{"type":{"label":"Mục tiêu Bot"},"text":name},{"press":{"text":"Tạo Bot"}}]
            if shot_issue(capture(png,actions),png,len(actions)) not in (None,"REQUESTS_PENDING"):
                return False
            deadline = time.monotonic()+8
            while time.monotonic()<deadline:
                stored = (plugin_data(profile,"storage.json") or {}).get("portable.bots.v1")
                if (type(stored) is list and len(stored)==len(bots)+1 and stored[:-1]==bots and
                        type(stored[-1]) is str and UUID.fullmatch(stored[-1]) and stored[-1] not in bots and
                        data(stored,names+[name])==instance):
                    bots.append(stored[-1])
                    names.append(name)
                    return True
                time.sleep(.1)
            return False

        newer = install(new,NEW,new_bytes,OLD,stock)
        if not newer:
            return "ROLLBACK_UPGRADE_UNCONFIRMED"
        if not create(EXTRA[0],1):
            return "ROLLBACK_UPGRADED_WORKER_WRITE_UNCONFIRMED"
        previous = install(old,OLD,old_bytes,NEW,newer)
        if previous!=stock:
            return "ROLLBACK_REINSTALL_UNCONFIRMED"
        if not create(EXTRA[1],2) or current(OLD,stock)!=stock or data(bots,names)!=instance:
            return "ROLLBACK_RESTORED_WORKER_WRITE_UNCONFIRMED"
        return PASS
    except (OSError,TypeError,AttributeError,ValueError,KeyError,Rejected,sqlite3.Error,
            subprocess.SubprocessError,StageVerificationError):
        return "ROLLBACK_FIXTURE_FAILED"
