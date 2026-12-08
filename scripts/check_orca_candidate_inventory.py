"""Correlate private observations for one isolated Orca candidate; never load a plugin."""
import argparse
import json
from pathlib import Path
import re
import sys

from dreaming_slp.native_probe import _reject_constant, _unique_fields
from .check_orca_status import correlate_ready_local_runtime
from .verify_worker_install import StageVerificationError, _manifest, _snapshot

_MAX = 512 * 1024
_SHA = re.compile(r"[a-f0-9]{64}")
_KEY = "local.slp-control"


def check(stage, *, expected_stage, expected_orca_content, expected_pid, expected_version, phase, packet):
    def verdict(code):
        return {"classification":code,"nativeGui":"NOT_RUN","nativeProvider":"NOT_RUN"}

    def result(observation):
        if (not isinstance(observation,dict) or set(observation)!={"ok","result"}
                or observation["ok"] is not True or not isinstance(observation["result"],dict)):
            raise ValueError()
        return observation["result"]

    def status(observation):
        return json.dumps(observation,ensure_ascii=True,allow_nan=False).encode("ascii"),0

    if (not isinstance(expected_stage,str) or not _SHA.fullmatch(expected_stage)
            or not isinstance(expected_orca_content,str) or not _SHA.fullmatch(expected_orca_content)
            or phase not in ("before","after")):
        return verdict("INVALID_EXPECTATION")
    fields = {"before","after","inventory","inspect"} | ({"load","preloadInventory"} if phase=="after" else set())
    if not isinstance(packet,dict) or set(packet)!=fields:
        return verdict("INVALID_PACKET")
    try:
        stage = Path(stage)
        files, stage_hash = _snapshot(stage)
        _manifest(files["orca-plugin.json"])
        stage = stage.resolve(strict=True)
        manifest = json.loads(files["orca-plugin.json"])
        if stage_hash != expected_stage:
            return verdict("STAGE_DIGEST_MISMATCH")
        if correlate_ready_local_runtime(status(packet["before"]),status(packet["after"]),
                    expected_version=expected_version,expected_pid=expected_pid) != "MATCHED_READS":
            return verdict("RUNTIME_UNCONFIRMED")
        inspected = result(packet["inspect"])
        plugin = inspected.get("plugin")
        identity = manifest["name"],manifest["version"]
        if (inspected.get("path")!=str(stage) or inspected.get("file")!=str(stage/"orca-plugin.json")
                or inspected.get("valid") is not True or inspected.get("kind")!="plugin"
                or inspected.get("contentHash") != expected_orca_content or not isinstance(plugin,dict)
                or plugin.get("pluginKey") != _KEY or (plugin.get("name"),plugin.get("version")) != identity):
            return verdict("INSPECT_MISMATCH")
        def candidates(observation):
            plugins = result(observation).get("plugins")
            if (not isinstance(plugins,list) or len(plugins)>2000 or any(
                    not isinstance(item,dict) or not isinstance(item.get("pluginKey"),str)
                    or not item["pluginKey"] for item in plugins)):
                raise ValueError()
            return [item for item in plugins if item["pluginKey"].casefold()==_KEY]

        matches = candidates(packet["inventory"])
        if phase == "before":
            return verdict("KEY_COLLISION" if matches else "MATCHED_PRELOAD_READS")
        if candidates(packet["preloadInventory"]):
            return verdict("KEY_COLLISION")
        if len(matches) != 1:
            return verdict("INVENTORY_MISMATCH")
        loaded = result(packet["load"])
        row = matches[0]

        def matching_row(item):
            return (isinstance(item,dict) and item.get("pluginKey")==_KEY and
                    item.get("version")==identity[1] and item.get("isDev") is True
                    and item.get("execution")=="trusted-worker" and item.get("status") in ("idle","running"))

        if (not matching_row(row) or loaded.get("path") != str(stage) or loaded.get("pluginKey") != _KEY
                or not matching_row(loaded.get("plugin"))):
            return verdict("LOAD_MISMATCH")
        return verdict("MATCHED_POSTLOAD_READS")
    except (ValueError,KeyError,TypeError,OSError,RuntimeError,StageVerificationError):
        return verdict("UNVERIFIED_OBSERVATION")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage",required=True,type=Path)
    parser.add_argument("--expected-stage",required=True)
    parser.add_argument("--expected-orca-content",required=True)
    parser.add_argument("--expected-pid",required=True,type=int)
    parser.add_argument("--expected-version",required=True)
    parser.add_argument("--phase",required=True,choices=("before","after"))
    opts=parser.parse_args()
    raw=sys.stdin.buffer.read(_MAX+1)
    try:
        packet=json.loads(raw,object_pairs_hook=_unique_fields,parse_constant=_reject_constant) if len(raw)<=_MAX else None
    except (ValueError,RecursionError):
        packet=None
    receipt=check(**vars(opts),packet=packet)
    print(json.dumps(receipt,sort_keys=True))
    return 0 if receipt["classification"].startswith("MATCHED_") else 2


if __name__=="__main__":
    raise SystemExit(main())
