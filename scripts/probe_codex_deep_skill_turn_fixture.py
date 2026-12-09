"""Pass one reviewed deep-path skill to a pinned Codex turn and a local text-only fixture."""
import argparse
import json
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
import time

from dreaming_slp.native_probe import ProbeError, _pinned_binary
from dreaming_slp.skills import SkillRegistry
from dreaming_slp.store import Rejected, Store
from .probe_codex_cold_fixture import FIXTURE_INPUTS, FixtureBlocked, configure, loopback, observe, result, scope_from, session
from .probe_codex_skill_catalog import _SKILL, _discover, _prepare, _units

DEEP_MARKER = "dslp-selected-deep-reviewed-body-v1"
OTHER_MARKER = "dslp-other-skill-body-do-not-send"


def selected_input(value):
    # Look at model input only. The plain user task, skill name and path do
    # not contain these test markers, and the other Run's marker is forbidden.
    if type(value) is not list:
        return False
    content = json.dumps(value)
    return DEEP_MARKER in content and OTHER_MARKER not in content


def execute(executable, signature, root, provider, report):
    env = configure(root,provider.server_address[1])
    registry = SkillRegistry(Store(root/"fixture.sqlite"))
    baseline = _prepare(registry,root,"primary",0,marker=OTHER_MARKER+"\n")
    deep = _prepare(registry,root,"neighbor",1,deep=True,marker=DEEP_MARKER+"\n")
    primary, project, entry = baseline[0],deep[0],deep[1]
    if not (_units(baseline[1]) < 260 < _units(entry)) or baseline[-1]==deep[-1]:
        raise FixtureBlocked("path_depth")
    configuration = root/"codex"/"config.toml"
    with configuration.open("a",encoding="utf-8") as config:
        for path in (primary,project):
            config.write(f"\n[projects.{json.dumps(str(path),ensure_ascii=False)}]\ntrust_level = 'trusted'\n")
    provider.fixture_input_check = selected_input
    report["stage"] = "catalog"
    with session(executable,signature,root,env,workspace=primary) as rpc:
        if _discover(rpc,baseline)==_discover(rpc,deep):
            raise FixtureBlocked("scope")
        report["stage"] = "deep-thread"
        scope = scope_from(result(rpc,"thread/start",{
            "cwd":str(project),"ephemeral":False,"sandbox":"read-only","approvalPolicy":"never"}),project)
        if _discover(rpc,deep)!=deep[-1]:
            raise FixtureBlocked("pin")
        report["stage"] = "one-explicit-skill-input"
        row = result(rpc,"turn/start",{"threadId":scope["thread_id"],"input":[
            {"type":"text","text":FIXTURE_INPUTS[0],"text_elements":[]},
            {"type":"skill","name":_SKILL,"path":str(entry)}]}).get("turn")
        turn = row.get("id") if type(row) is dict else None
        if type(turn) is not str or not re.fullmatch(r"[A-Za-z0-9_-]{1,120}",turn):
            raise FixtureBlocked("turn")
        report["stage"] = "scoped-model-input"
        deadline = time.monotonic()+12
        while time.monotonic()<deadline and not provider.fixture_rejected:
            if observe(rpc,project,scope,turn):
                break
            time.sleep(.15)
        else:
            return False
        report["stage"] = "exact-receipts"
        return provider.fixture_calls==1 and not provider.fixture_rejected


def inspect(executable, sha):
    report = {"classification":"CODEX_DEEP_SKILL_TURN_UNCONFIRMED","stage":"executable-pin",
              "model":"LOOPBACK_FIXTURE_ONLY","providerAuth":"NOT_TESTED","installedAcceptance":"NOT_RUN","orcaGui":"NOT_RUN"}
    path = Path(executable)
    if not path.is_absolute() or not re.fullmatch(r"[a-f0-9]{64}",sha):
        return report
    pin, signature = _pinned_binary(path,sha)
    if pin!="matched":
        return report
    report["stage"] = "private-fixture"
    try:
        with TemporaryDirectory(prefix="dslp-deep-skill-turn-") as tmp, loopback() as provider:
            if not execute(path,signature,Path(tmp).resolve(strict=True),provider,report):
                return report
    except (OSError, ValueError, FixtureBlocked, ProbeError, Rejected, subprocess.SubprocessError):
        return report
    return {**report,"classification":"CODEX_DEEP_SKILL_TURN_LOOPBACK_ONLY","stage":"verified",
            "deepSkillPath":"OVER_260_UTF16_UNITS","skillBody":"EXACT_SELECTED_SCOPE","fixtureTurns":1}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable")
    parser.add_argument("--sha256",required=True)
    args=parser.parse_args()
    report=inspect(args.executable,args.sha256)
    print(json.dumps(report,sort_keys=True))
    return 0 if report["classification"]=="CODEX_DEEP_SKILL_TURN_LOOPBACK_ONLY" else 2


if __name__=="__main__":
    raise SystemExit(main())
