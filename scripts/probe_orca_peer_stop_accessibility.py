"""Use only the admitted fixture Orca window's OS accessibility controls."""
from pathlib import Path
import subprocess

from .check_panel_task_proof import UUID
from .probe_orca_dev_worker import KEY, _ok, _rpc
from .probe_orca_owned_window import restore_fixture_window

STAGES = {
    b"LOAD_ASSEMBLIES",b"OWNED_ROOT",b"SELECTED_RUN",b"INVOKE_RUN",b"STOPPED_ROW",b"STOP_CONTROL",
    b"INVOKE_STOP",b"CONFIRMATION_QUESTION",b"INVOKE_DIALOG",b"DIALOG_CLOSED",
}
REASONS = {
    3:"OWNED_WINDOW_UNCONFIRMED",4:"SELECTED_RUN_CONTROL_UNCONFIRMED",
    5:"STOP_CONTROL_UNCONFIRMED",6:"EXACT_CONFIRMATION_SCOPE_UNCONFIRMED",
    7:"DIALOG_CONTROL_UNCONFIRMED",8:"STOPPED_ROW_UNCONFIRMED",9:"DIALOG_DID_NOT_CLOSE",
    10:"TEXT_TREE_OVER_LIMIT",11:"PREEXISTING_STOP_DIALOG",12:"VISIBLE_DIALOG_SCOPE_UNCONFIRMED",13:"STOPPED_ROW_HAS_STALE_CONTROL",
}


def last_stage(raw):
    prefix = b"STOP_STAGE_"
    if type(raw) is bytes and len(raw) <= 4096:
        for line in reversed(raw.splitlines()):
            if line.startswith(prefix) and line[len(prefix):] in STAGES:
                return line[len(prefix):].decode("ascii")
    return "BEFORE_TRACE"



def observe_peer_stop(cli, env, pid, run, neighbor, mode, *, identity):
    if (type(pid) is not int or pid < 1 or mode not in ("cancel","confirm","after") or run==neighbor
            or any(not isinstance(key,str) or not UUID.fullmatch(key) for key in (run,neighbor))):
        return "SCOPE_UNCONFIRMED"
    system = Path(env.get("SystemRoot",""))
    exe = system/"System32/WindowsPowerShell/v1.0/powershell.exe"
    if not system.is_absolute() or not exe.is_file():
        return "UIA_UNAVAILABLE"
    if not identity():
        return "OWNED_WINDOW_UNCONFIRMED"
    opened = _ok(_rpc(cli,env,"plugin","open",KEY,"--panel","slp-control"))
    if (opened.get("pluginKey"),opened.get("kind"),opened.get("panelId"))!=(KEY,"panel","slp-control"):
        return "PANEL_OPEN_UNCONFIRMED"
    handle = restore_fixture_window(pid)
    if not handle or not identity():
        return "OWNED_WINDOW_UNCONFIRMED"
    try:
        reply = subprocess.run([exe,"-NoLogo","-NoProfile","-NonInteractive","-File",
            Path(__file__).with_suffix(".ps1").resolve(),str(handle),str(pid),run,neighbor,mode],
            env=env,stdin=subprocess.DEVNULL,capture_output=True,timeout=50,check=False)
    except subprocess.TimeoutExpired as error:
        return "UIA_TIMEOUT_"+last_stage(error.stdout)
    except OSError:
        return "UIA_PROCESS_START_UNCONFIRMED"
    if not identity():
        return "OWNED_WINDOW_UNCONFIRMED"
    expected = b"STOP_AFTER_UIA_MATCHED" if mode=="after" else b"STOP_DIALOG_UIA_MATCHED"
    lines = reply.stdout.splitlines()
    if (reply.returncode==0 and lines and lines[-1]==expected and len(lines)<=16 and
            all(line.startswith(b"STOP_STAGE_") and line[len(b"STOP_STAGE_"):] in STAGES for line in lines[:-1])):
        return None
    return REASONS.get(reply.returncode,"UIA_RESULT_UNCONFIRMED_"+last_stage(reply.stdout))
