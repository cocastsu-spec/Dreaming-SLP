"""Exact synthetic Browser registry labels for the installed panel probe."""
import time

READ = "Đọc trạng thái trình duyệt của Run"
BLOCKED = "Bản chờ bật: Thành phần chưa sẵn sàng: slp-runbox."
READY = "Bản đang bật: Đủ thành phần phụ thuộc trong sổ đăng ký."
BACKEND_UNVERIFIED = "Chưa xác minh trình duyệt đang chạy."


def observe_dependency(run, phase, read, press, *, pause=time.sleep):
    """Observe one phase; never repeat a dispatched click or infer backend health."""
    if phase not in ("BLOCKED", "READY"):
        raise ValueError("unknown dependency stage")
    selected = run + " (đang xem)"
    if selected not in read():
        return "BROWSER_DEPENDENCY_SELECTION_UNCONFIRMED"
    if not press(READ):
        return "BROWSER_DEPENDENCY_READ_UNCONFIRMED"
    for _ in range(20):
        names = read()
        if names and selected not in names:
            return "BROWSER_DEPENDENCY_SELECTION_CHANGED"
        if BACKEND_UNVERIFIED in names:
            if phase == "BLOCKED" and BLOCKED in names and READY not in names:
                return "BROWSER_DEPENDENCY_BLOCKED_OBSERVED"
            if phase == "READY" and READY in names and BLOCKED not in names:
                return "BROWSER_DEPENDENCY_READY_OBSERVED"
        pause(.3)
    return "BROWSER_DEPENDENCY_LABELS_UNCONFIRMED"


def observe_installed(cli, env, pid, run, phase, *, identity):
    import subprocess
    from pathlib import Path

    from .probe_orca_dev_worker import KEY, _ok, _rpc
    from .probe_orca_linux_file_view import UUID
    from .probe_orca_x11_window import restore_fixture_window

    if (type(pid) is not int or pid < 1 or not UUID.fullmatch(run) or phase not in {"BLOCKED", "READY"}
            or not env.get("DBUS_SESSION_BUS_ADDRESS") or not identity()):
        return "BROWSER_DEPENDENCY_SCOPE_CHANGED"
    opened = _ok(_rpc(cli, env, "plugin", "open", KEY, "--panel", "slp-control"))
    if ((opened.get("pluginKey"), opened.get("kind"), opened.get("panelId")) != (KEY, "panel", "slp-control")
            or restore_fixture_window(pid, env) is None or not identity()):
        return "BROWSER_DEPENDENCY_PANEL_UNCONFIRMED"
    try:
        reply = subprocess.run(["/usr/bin/python3", "-B", "-E", "-s", "-X", "utf8", "-m",
                                "scripts.probe_orca_linux_run_journal", str(pid), run, run, phase],
                               cwd=Path(__file__).resolve().parent.parent, env=env, stdin=subprocess.DEVNULL,
                               capture_output=True, timeout=28, check=False)
    except (OSError, subprocess.SubprocessError):
        return "BROWSER_DEPENDENCY_READER_FAILED"
    if not identity():
        return "BROWSER_DEPENDENCY_SCOPE_CHANGED"
    if reply.returncode or len(reply.stdout) > 64 or not reply.stdout.isascii():
        return "BROWSER_DEPENDENCY_READER_FAILED"
    result = reply.stdout.strip().decode()
    return result if result in {
        "BROWSER_DEPENDENCY_BLOCKED_OBSERVED", "BROWSER_DEPENDENCY_READY_OBSERVED",
        "BROWSER_DEPENDENCY_SELECTION_UNCONFIRMED", "BROWSER_DEPENDENCY_READ_UNCONFIRMED",
        "BROWSER_DEPENDENCY_SELECTION_CHANGED", "BROWSER_DEPENDENCY_LABELS_UNCONFIRMED",
    } else "BROWSER_DEPENDENCY_READER_FAILED"
