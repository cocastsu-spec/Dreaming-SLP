"""Observe the live Orca panel in the disposable CI desktop, not a scenario replay."""
import struct
import subprocess

from .probe_orca_dev_worker import KEY, _ok, _rpc, inspect_worker


def _panel_result(reply, png, *, allow_pending=False):
    read = _ok(reply)
    if (read.get("path") != str(png) or "scenario" in read or read.get("replay",False) is not False or
            read.get("settled") is not True or read.get("errors") != [] or
            type(read.get("pendingRequests")) is not int or read["pendingRequests"] < 0 or
            (not allow_pending and read["pendingRequests"] != 0) or
            any(type(read.get(k)) is not int or not 1 <= read[k] <= 4096 for k in ("width","height"))):
        return False
    if not png.is_file() or png.is_symlink() or not 24 <= png.stat().st_size <= 5*1024*1024:
        return False
    with png.open("rb") as handle:
        prefix = handle.read(24)
    if len(prefix) != 24 or prefix[:16] != b"\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR":
        return False
    return struct.unpack(">II",prefix[16:24]) == (read["width"],read["height"])


def inspect_desktop_panel(cli,env,temp,*, worker_probe=None, worker_success="LOCAL_DEV_WORKER_OBSERVED",
                          success="LINUX_DESKTOP_PANEL_OBSERVED"):
    try:
        # No real projects, provider logins, agents or external connections.
        fixture = temp/"Fixture project"
        fixture.mkdir()
        if not _ok(_rpc(cli,env,"repo","add","--path",str(fixture),"--kind","folder")):
            return "DESKTOP_FIXTURE_FOLDER_UNCONFIRMED"
        worker = (inspect_worker if worker_probe is None else worker_probe)(cli,env,temp)
        if worker != worker_success:
            return worker
        screenshot = temp/"private-live-panel.png"
        reply = _rpc(cli,env,"plugin","shot",KEY,"--panel","slp-control","--out",str(screenshot))
        return success if _panel_result(reply,screenshot) else "DESKTOP_LIVE_PANEL_NOT_OBSERVED"
    except (OSError,ValueError,TypeError,AttributeError,subprocess.SubprocessError):
        return "DESKTOP_PANEL_PROBE_FAILED"
