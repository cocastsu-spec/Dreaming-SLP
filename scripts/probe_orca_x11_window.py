"""Minimize only the pinned Orca process's single managed window on CI Xvfb."""
import re
import subprocess
from .probe_orca_owned_window import set_exact_window_state


def minimize_fixture_window(pid, env, *, run=subprocess.run):
    if not re.fullmatch(r":[0-9]{1,5}(?:\.[0-9]{1,2})?", env.get("DISPLAY", "")) or not env.get("XAUTHORITY"):
        return False

    def command(*argv):
        result = run(argv, env=env, stdin=subprocess.DEVNULL, capture_output=True, check=False, timeout=4)
        return result.stdout.decode("ascii") if result.returncode == 0 and len(result.stdout) <= 4096 else None

    def candidates():
        text = command("/usr/bin/xprop", "-root", "_NET_CLIENT_LIST")
        match = re.fullmatch(r"_NET_CLIENT_LIST\(WINDOW\): window id # (0x[a-f0-9]+(?:, 0x[a-f0-9]+)*)\s*", text or "")
        return tuple(str(int(value, 16)) for value in match[1].split(", ")) if match else ()

    def owner(window):
        text = command("/usr/bin/xprop", "-id", window, "_NET_WM_PID")
        match = re.fullmatch(r"_NET_WM_PID\(CARDINAL\) = ([0-9]+)\s*", text or "")
        return int(match[1]) if match else None

    def iconic(window):
        text = command("/usr/bin/xprop", "-id", window, "WM_STATE")
        return re.search(r"(?m)^\s*window state: Iconic\s*$", text or "") is not None

    try:
        return set_exact_window_state(pid, candidates, owner, iconic,
                                      lambda window: command("/usr/bin/xdotool", "windowminimize", window) is not None) is not None
    except (OSError, ValueError, subprocess.SubprocessError):
        return False
