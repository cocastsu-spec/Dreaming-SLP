"""Read only the isolated Windows fixture's Orca File Changes accessibility view."""
from pathlib import Path
import re
import subprocess

from .probe_orca_dev_worker import KEY, _ok, _rpc
from .probe_orca_folder_file_view import MARKERS, TREE_ONLY
from .probe_orca_owned_window import restore_fixture_window


UUID = re.compile(r"[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}")


def observe_file_view(cli, env, pid, target, run, neighbor_run, committed, *, identity, peer_fallback=False):
    if (type(pid) is not int or pid < 1 or type(target) is not int or target not in (0, 1)
            or type(committed) is not bool or run == neighbor_run
            or any(type(value) is not str or not UUID.fullmatch(value) for value in (run, neighbor_run))):
        return "UIA_SCOPE_UNCONFIRMED"
    system = Path(env.get("SystemRoot", ""))
    exe = system / "System32/WindowsPowerShell/v1.0/powershell.exe"
    script = Path(__file__).with_suffix(".ps1").resolve()
    if not system.is_absolute() or not exe.is_file():
        return "UIA_NOT_AVAILABLE"
    if not identity():
        return "UIA_SCOPE_UNCONFIRMED"
    opened = _ok(_rpc(cli, env, "plugin", "open", KEY, "--panel", "slp-control"))
    if (opened.get("pluginKey"), opened.get("kind"), opened.get("panelId")) != (KEY, "panel", "slp-control"):
        return "UIA_OPEN_UNCONFIRMED"
    handle = restore_fixture_window(pid)
    if not handle or not identity():
        return "UIA_WINDOW_UNCONFIRMED"
    try:
        result = subprocess.run(
            [exe, "-NoLogo", "-NoProfile", "-NonInteractive", "-File", script, str(handle), str(pid),
             run, neighbor_run, MARKERS[target], MARKERS[1 - target], "2" if committed else "0",
             "Kiểm tra Peer đang chạy" if peer_fallback else "Xem file thay đổi",
             "PeerFallback" if peer_fallback else "Files"], env=env, stdin=subprocess.DEVNULL,
            capture_output=True, timeout=35, check=False)
    except subprocess.TimeoutExpired:
        return "UIA_READ_TIMED_OUT"
    except OSError:
        return "UIA_START_FAILED"
    if not identity():
        return "UIA_SCOPE_UNCONFIRMED"
    if result.returncode == 0:
        if peer_fallback:
            return None if result.stdout.strip() == b"PEER_FALLBACK_UIA_MATCHED" else "UIA_PEER_FALLBACK_UNCONFIRMED"
        if result.stdout.strip() == b"FILE_VIEW_UIA_MATCHED":
            return None
        if result.stdout.strip() == b"FILE_VIEW_UIA_TREE_ONLY":
            return TREE_ONLY
    return {3: "UIA_WINDOW_UNCONFIRMED", 4: "UIA_CONTROL_UNCONFIRMED", 5: "UIA_INVOKE_UNAVAILABLE",
            6: "UIA_RUN_UNCONFIRMED", 7: "UIA_FILE_HEADING_UNCONFIRMED", 8: "UIA_COUNTS_UNCONFIRMED",
            9: "UIA_ROWS_UNCONFIRMED", 10: "UIA_NEIGHBOR_VISIBLE",
            11: "UIA_WORKTREE_READ_ERROR", 12: "UIA_FILE_HEADING_OFFSCREEN",
            13: "UIA_RESULT_SCROLL_FAILED", 14: "UIA_PEER_FALLBACK_UNCONFIRMED",
            15: "UIA_PEER_FALLBACK_STALE"}.get(result.returncode, "UIA_FAILED")
