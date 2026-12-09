"""Use only the admitted fixture Orca window's OS accessibility controls."""
from pathlib import Path
import subprocess

from .check_panel_task_proof import UUID
from .probe_orca_dev_worker import KEY, _ok, _rpc
from .probe_orca_owned_window import restore_fixture_window

REASONS = {
    3:"OWNED_WINDOW_UNCONFIRMED",4:"SELECTED_RUN_CONTROL_UNCONFIRMED",
    5:"STOP_CONTROL_UNCONFIRMED",6:"EXACT_CONFIRMATION_SCOPE_UNCONFIRMED",
    7:"DIALOG_CONTROL_UNCONFIRMED",8:"STOPPED_ROW_UNCONFIRMED",9:"DIALOG_DID_NOT_CLOSE",
}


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
            env=env,stdin=subprocess.DEVNULL,capture_output=True,timeout=30,check=False)
    except (OSError,subprocess.TimeoutExpired):
        return "UIA_READ_UNCONFIRMED"
    if not identity():
        return "OWNED_WINDOW_UNCONFIRMED"
    expected = b"STOP_AFTER_UIA_MATCHED" if mode=="after" else b"STOP_DIALOG_UIA_MATCHED"
    if reply.returncode==0 and reply.stdout.strip()==expected:
        return None
    return REASONS.get(reply.returncode,"UIA_RESULT_UNCONFIRMED")
