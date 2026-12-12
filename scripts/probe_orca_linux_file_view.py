"""Read the accessibility tree of the owned Linux Orca fixture, not its viewport."""
from pathlib import Path
import re
import subprocess
import sys
import time
from unicodedata import normalize

from .probe_orca_dev_worker import KEY, _ok, _rpc
from .probe_orca_folder_file_view import MARKERS, TREE_ONLY
from .probe_orca_x11_window import restore_fixture_window

UUID = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}")
VIEW_BUTTON = "Xem file thay đổi"
ACTIVE_RUN = " (đang xem)"
PEER_BUTTON = "Kiểm tra Peer đang chạy"
PEER_TIME_PREFIX = "Kiểm tra lúc "
PEER_RUNTIME_SUFFIX = " (giờ máy): Runtime báo "
PEER_UNKNOWN_SUFFIX = " (giờ máy): Chưa xác minh được trạng thái runtime"
_PEER_UNAVAILABLE = re.compile(re.escape(PEER_TIME_PREFIX) +
                               r"[0-9][0-9/:,. -]{9,47}" + re.escape(PEER_UNKNOWN_SUFFIX))


def check_peer_fallback(names, run, neighbor, *, before=False):
    # The caller verifies the exact durable Run on both sides of the read.
    # Chromium may fragment the long diagnostic row; it is not used as
    # a positive requirement here. Any visible conflicting row fails.
    labels = [" ".join(normalize("NFC",name).split()) for name in names]
    own = f"peer-{run}:same-task:"
    if any((name.startswith("peer-") and ":same-task:" in name and not name.startswith(own)) or
           name.startswith(f"peer-{neighbor}:") or
           (name.startswith(PEER_TIME_PREFIX) and PEER_RUNTIME_SUFFIX in name) for name in labels):
        return "AT_SPI_FOREIGN_OR_ERROR"
    shown = any(_PEER_UNAVAILABLE.fullmatch(name) for name in labels)
    if before:
        return "AT_SPI_PEER_FALLBACK_STALE" if shown else None
    return None if shown else "AT_SPI_PEER_UNKNOWN_LABEL_UNCONFIRMED"


def check_labels(names, run, neighbor, own, foreign, committed):
    names = set(names)  # Chromium can expose the same label on a Text node and its wrapper.
    def matches(name, fixture):
        return re.search(rf"\b{re.escape(fixture)}\.md$", name) is not None

    if any(matches(name, foreign) or name.startswith(f"Run {neighbor} · Task ")
           or re.match(r"Ch.a.*worktree c.a Task\.", name) for name in names):
        return "AT_SPI_FOREIGN_OR_ERROR"
    if not {"File Changes", f"Run {run} · Task same-task · Lần giao 1",
            f"Đã commit: {committed} · Chưa commit: {2 - committed}"} <= names:
        return "AT_SPI_SCOPE_LABELS_UNCONFIRMED"
    if sum(matches(name, own) for name in names) != 1 or sum(
            matches(name, "SHAREDFILE") for name in names) != 1:
        return "AT_SPI_ROWS_UNCONFIRMED"
    return None


class TreeBounds(ValueError):
    pass


def descendants(root):
    stack = [(root, 0)]
    remaining = 2000
    while stack:
        node, depth = stack.pop()
        remaining -= 1
        count = node.get_child_count()
        if remaining < 0 or depth > 45 or not 0 <= count <= 2000 or count + len(stack) > remaining:
            raise TreeBounds("unbounded accessibility tree")
        yield node
        for index in range(count - 1, -1, -1):
            child = node.get_child_at_index(index)
            if child is not None:
                stack.append((child, depth + 1))


def observe_labels(read_names, classify, *, transient, attempts, pause=time.sleep):
    """Re-observe a changing tree after one action; never hold stale nodes."""
    for attempt in range(attempts):
        try:
            result = classify(read_names())
        except transient:
            # Chromium can retire a node while AT-SPI is reading its name.
            # Discard the entire partial observation rather than combining rows.
            result = "AT_SPI_RESULT_TREE_UNAVAILABLE"
        except TreeBounds:
            return "AT_SPI_TREE_BOUNDS"
        if result is None or result == "AT_SPI_FOREIGN_OR_ERROR":
            return result
        if attempt + 1 < attempts:
            pause(.3)
    return result


def read_control(nodes, button, run, neighbor, *, get_name, is_button, enabled):
    """Recognize the currently selected Run before authorizing a read action."""
    labelled = [(" ".join(normalize("NFC",get_name(node) or "").split()),node) for node in nodes]
    buttons = [(name,node) for name,node in labelled if is_button(node)]
    if any(name==neighbor+ACTIVE_RUN for name,_ in buttons):
        return "AT_SPI_CONTROL_FOREIGN_SELECTION",None
    if (sum(name==run+ACTIVE_RUN for name,_ in buttons)!=1 or
            sum(name==neighbor for name,_ in buttons)!=1):
        return "AT_SPI_RUN_SELECTION_PENDING",None
    exact = [node for name,node in buttons if name==button]
    if len(exact) > 1:
        return "AT_SPI_CONTROL_AMBIGUOUS",None
    if not exact:
        return ("AT_SPI_CONTROL_WRONG_ROLE" if any(name==button for name,_ in labelled)
                else "AT_SPI_CONTROL_ABSENT"),None
    if not enabled(exact[0]):
        return "AT_SPI_CONTROL_DISABLED",None
    return None,exact[0]


def read_tree(pid, run, neighbor, own, foreign, committed, *, peer_fallback=False):
    import gi
    gi.require_version("Atspi", "2.0")
    from gi.repository import Atspi, GLib
    if Atspi.init() not in (0, 1):
        return "AT_SPI_NOT_AVAILABLE"

    def app():
        root = Atspi.get_desktop(0)
        count = root.get_child_count()
        if not 0 <= count <= 24:
            return None
        apps = []
        for i in range(count):
            child = root.get_child_at_index(i)
            if child is not None and child.get_process_id() == pid and child.get_role() == Atspi.Role.APPLICATION:
                apps.append(child)
        return apps[0] if len(apps) == 1 else None

    def live_tree():
        application = app()
        return list(descendants(application)) if application is not None else []

    try:
        state = "AT_SPI_APP_UNCONFIRMED"
        button = PEER_BUTTON if peer_fallback else VIEW_BUTTON
        for _ in range(12):
            nodes = live_tree()
            if not nodes:
                state = "AT_SPI_APP_UNCONFIRMED"
                time.sleep(.3)
                continue
            state, control = read_control(nodes,button,run,neighbor,get_name=lambda x:x.get_name(),
                is_button=lambda x:x.get_role()==Atspi.Role.PUSH_BUTTON,
                enabled=lambda x:x.get_state_set().contains(Atspi.StateType.ENABLED))
            if control is not None:
                if peer_fallback:
                    prior = check_peer_fallback([node.get_name() or "" for node in nodes],run,neighbor,before=True)
                    if prior:
                        return prior
                action = control.get_action_iface()
                if action is None or app() is None:
                    return "AT_SPI_ACTION_UNCONFIRMED"
                count = action.get_n_actions()
                if not 1 <= count <= 8:
                    return "AT_SPI_ACTION_UNCONFIRMED"
                actions = [i for i in range(count) if (action.get_action_name(i) or "").lower() in {"click", "press"}]
                if len(actions) != 1 or not action.do_action(actions[0]):
                    return "AT_SPI_ACTION_UNCONFIRMED"
                break
            if state in {"AT_SPI_CONTROL_AMBIGUOUS","AT_SPI_CONTROL_FOREIGN_SELECTION"}:
                return state
            time.sleep(.3)
        else:
            return state

        def classify(names):
            return (check_peer_fallback(names,run,neighbor) if peer_fallback else
                    check_labels(names,run,neighbor,own,foreign,committed))

        result = observe_labels(lambda: [node.get_name() or "" for node in live_tree()], classify,
                                transient=GLib.Error, attempts=24 if peer_fallback else 13)
        return result or ("AT_SPI_PEER_FALLBACK_MATCHED" if peer_fallback else "AT_SPI_TREE_MATCHED")
    except GLib.Error:
        # The exception may have occurred as the action was dispatched.
        # Do not repeat it when that outcome is uncertain.
        return "AT_SPI_ACTION_OR_CONTROL_UNAVAILABLE"
    except TreeBounds:
        return "AT_SPI_TREE_BOUNDS"
    except (ValueError, TypeError, AttributeError):
        return "AT_SPI_OBSERVATION_FAILED"


def observer(cli, env, pid, *, identity, peer_fallback=False):
    def read(target, run, neighbor, committed):
        if (type(pid) is not int or pid < 1 or type(target) is not int or target not in (0, 1)
                or type(committed) is not bool or run == neighbor
                or any(type(value) is not str or not UUID.fullmatch(value) for value in (run, neighbor))
                or not env.get("DBUS_SESSION_BUS_ADDRESS") or not identity()):
            return "AT_SPI_SCOPE_UNCONFIRMED"
        opened = _ok(_rpc(cli, env, "plugin", "open", KEY, "--panel", "slp-control"))
        if (opened.get("pluginKey"), opened.get("kind"), opened.get("panelId")) != (KEY, "panel", "slp-control"):
            return "AT_SPI_PLUGIN_OPEN_UNCONFIRMED"
        window = restore_fixture_window(pid, env)
        if window is None or not identity():
            return "AT_SPI_WINDOW_UNCONFIRMED"
        try:
            reply = subprocess.run(["/usr/bin/python3", "-B", "-E", "-s", "-X", "utf8",
                                    "-m", "scripts.probe_orca_linux_file_view",
                                    str(pid), run, neighbor, MARKERS[target], MARKERS[1-target],
                                    "peer-fallback" if peer_fallback else "2" if committed else "0"],
                                   env=env, cwd=Path(__file__).resolve().parent.parent,
                                   stdin=subprocess.DEVNULL, capture_output=True, timeout=24, check=False)
        except (OSError, subprocess.SubprocessError):
            return "AT_SPI_READER_FAILED"
        if not identity():
            return "AT_SPI_SCOPE_CHANGED"
        if reply.returncode or len(reply.stdout) > 64 or not reply.stdout.isascii():
            return "AT_SPI_READER_FAILED"
        result = reply.stdout.decode("ascii").strip()
        if result == ("AT_SPI_PEER_FALLBACK_MATCHED" if peer_fallback else "AT_SPI_TREE_MATCHED"):
            return None if peer_fallback else TREE_ONLY
        return result if result in {
            "AT_SPI_APP_UNCONFIRMED", "AT_SPI_CONTROL_AMBIGUOUS", "AT_SPI_CONTROL_FOREIGN_SELECTION",
            "AT_SPI_RUN_SELECTION_PENDING", "AT_SPI_CONTROL_WRONG_ROLE", "AT_SPI_CONTROL_ABSENT",
            "AT_SPI_CONTROL_DISABLED",
            "AT_SPI_ACTION_UNCONFIRMED", "AT_SPI_FOREIGN_OR_ERROR", "AT_SPI_SCOPE_LABELS_UNCONFIRMED",
            "AT_SPI_ROWS_UNCONFIRMED", "AT_SPI_OBSERVATION_FAILED", "AT_SPI_NOT_AVAILABLE",
            "AT_SPI_RESULT_TREE_UNAVAILABLE", "AT_SPI_ACTION_OR_CONTROL_UNAVAILABLE", "AT_SPI_TREE_BOUNDS",
            "AT_SPI_PEER_UNKNOWN_LABEL_UNCONFIRMED", "AT_SPI_PEER_FALLBACK_STALE",
        } else "AT_SPI_READER_FAILED"
    return read


def main():
    pid, run, neighbor, own, foreign, count = sys.argv[1:]
    try:
        peer_fallback = count == "peer-fallback"
        result = read_tree(int(pid), run, neighbor, own, foreign, 0 if peer_fallback else int(count),
                           peer_fallback=peer_fallback)
    except (ImportError, ValueError):
        result = "AT_SPI_NOT_AVAILABLE"
    print(result)


if __name__ == "__main__":
    main()
