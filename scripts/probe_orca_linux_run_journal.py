"""Observe two exact Run journals via the private Linux CI accessibility tree."""
from pathlib import Path
import re
import subprocess
import sys
import time
from unicodedata import normalize

from .probe_orca_dev_worker import KEY, _ok, _rpc
from .probe_orca_linux_file_view import UUID, TreeBounds, descendants
from .probe_orca_x11_window import restore_fixture_window

BUTTON = "Đọc hoạt động mới"
SELECTED = " (đang xem)"
FIRST = "#1 · CreateRun · thế hệ 1"
SECOND = "#2 · ReplaceSupervisor · thế hệ 1"
BOUNDARY = "#50 · ReplaceSupervisor · thế hệ 1"
NEXT = "#51 · AddTask · thế hệ 1"
GAP = "Timeline thiếu sự kiện. Các dòng cũ chỉ để tham khảo."
MATCHED = "AT_SPI_JOURNAL_MATCHED"


READ_FAILURE = re.compile(r"AT_SPI_JOURNAL_(?:INITIAL|NEIGHBOR|RETURN)_(?:BASE|FIRST|NEXT)_(?:EMPTY|SCOPE|ROWS_[1-7])")


def exercise(run, neighbor, read, press, *, pause=time.sleep):
    # The enclosing readback pins the exact journal heads and event contents in
    # SQLite on both sides. Here confirm only the exact scoped journal labels.
    def observe(phase, active, other, expected=(), absent=(), settled_absent=()):
        for _ in range(20):
            names = read()
            if not names:
                reason = "EMPTY"
            elif active+SELECTED not in names or other not in names or other+SELECTED in names:
                reason = "SCOPE"
            else:
                if GAP in names or any(label in names for label in absent):
                    return "AT_SPI_JOURNAL_CONFLICT"
                if all(label in names for label in expected):
                    return ("AT_SPI_JOURNAL_CONFLICT" if any(label in names for label in settled_absent)
                            else None)
                reason = "ROWS_" + str(sum(1 << idx for idx, label in enumerate(expected) if label not in names))
            pause(.3)
        # Stable, synthetic progress codes only; never log tree contents.
        return "AT_SPI_JOURNAL_" + phase + "_" + reason

    markers = (FIRST, SECOND, BOUNDARY, NEXT)
    for phase, target, other, head, selector in (
            ("INITIAL", run, neighbor, 51, run+SELECTED),
            ("NEIGHBOR", neighbor, run, 1, neighbor), ("RETURN", run, neighbor, 51, run)):
        if not press(selector):
            return "AT_SPI_JOURNAL_SELECTION_UNCONFIRMED"
        issue = observe(phase+"_BASE",target,other,absent=markers)
        if issue:
            return issue
        if not press(BUTTON):
            return "AT_SPI_JOURNAL_ACTION_UNCONFIRMED"
        issue = observe(phase+"_FIRST",target,other,
                        expected=(FIRST,SECOND,BOUNDARY) if head==51 else (FIRST,),
                        absent=(NEXT,) if head==51 else markers[1:])
        if issue:
            return issue
        if head==51:
            if not press(BUTTON):
                return "AT_SPI_JOURNAL_ACTION_UNCONFIRMED"
            # The first page may still be visible while the next page loads.
            issue = observe(phase+"_NEXT",target,other,expected=(SECOND,BOUNDARY,NEXT),
                            settled_absent=(FIRST,))
            if issue:
                return issue
    return MATCHED


def journal_labels(nodes, name, text, *, known=None):
    labels = set()
    if known is None:
        known = {FIRST, SECOND, BOUNDARY, NEXT, GAP}
    count = 0
    for node in nodes:
        display = name(node)
        if display:
            labels.add(display)
        # An accessibility name is not always the node's rendered Text.
        # Read the single node, never concatenate labels across the tree.
        if display in known or (display and not any(value.startswith(display) for value in known)):
            continue
        count += 1
        if count > 160:
            raise TreeBounds
        observed = text(node)
        if observed:
            labels.add(observed)
    return labels


def read_owned_tree(pid, run, neighbor, *, dependency_phase=None):
    from .probe_orca_dependency_labels import BACKEND_UNVERIFIED, BLOCKED, READY, observe_dependency
    import gi
    gi.require_version("Atspi", "2.0")
    from gi.repository import Atspi, GLib
    if Atspi.init() not in (0, 1):
        return "AT_SPI_JOURNAL_UNAVAILABLE"

    def tree():
        root = Atspi.get_desktop(0)
        count = root.get_child_count()
        if not 0 <= count <= 24:
            raise TreeBounds
        apps = []
        for index in range(count):
            child = root.get_child_at_index(index)
            if child is not None and child.get_role()==Atspi.Role.APPLICATION and child.get_process_id()==pid:
                apps.append(child)
        return list(descendants(apps[0])) if len(apps)==1 else []

    def normalized(value):
        return " ".join(normalize("NFC",value or "").split())

    def label(node):
        return normalized(node.get_name())

    def node_text(node):
        if node.get_role() not in {Atspi.Role.TEXT,Atspi.Role.LABEL,Atspi.Role.PARAGRAPH,Atspi.Role.STATIC}:
            return ""
        interface = node.get_text_iface()
        if interface is None:
            return ""
        chars = Atspi.Text.get_character_count(interface)
        return normalized(Atspi.Text.get_text(interface,0,chars)) if 0 < chars <= 120 else ""

    def read():
        try:
            return journal_labels(tree(), label, node_text,
                                  known={BACKEND_UNVERIFIED, BLOCKED, READY} if dependency_phase else None)
        except GLib.Error:
            return set()

    def press(name):
        for _ in range(20):
            try:
                controls = [node for node in tree() if node.get_role()==Atspi.Role.PUSH_BUTTON
                            and label(node)==name and node.get_state_set().contains(Atspi.StateType.ENABLED)]
            except GLib.Error:
                controls = []
            if controls:
                if len(controls)!=1:
                    return False
                action = controls[0].get_action_iface()
                if action is None or not 1 <= action.get_n_actions() <= 8:
                    return False
                matches = [i for i in range(action.get_n_actions())
                           if (action.get_action_name(i) or "").lower() in {"click","press"}]
                return len(matches)==1 and action.do_action(matches[0])
            time.sleep(.3)
        return False

    try:
        if dependency_phase:
            return observe_dependency(run, dependency_phase, read, press)
        return exercise(run,neighbor,read,press)
    except (GLib.Error,TreeBounds,ValueError,TypeError,AttributeError):
        # If an action failed after dispatch, do not send it again.
        return "AT_SPI_JOURNAL_OBSERVATION_FAILED"


def observe_journal(cli, env, pid, run, neighbor, stage, head, *, identity):
    if (type(pid) is not int or pid<1 or stage!="RUN_JOURNAL" or head!=51 or run==neighbor
            or not all(isinstance(key,str) and UUID.fullmatch(key) for key in (run,neighbor))
            or not env.get("DBUS_SESSION_BUS_ADDRESS") or not identity()):
        return "AT_SPI_JOURNAL_SCOPE_UNCONFIRMED"
    opened = _ok(_rpc(cli,env,"plugin","open",KEY,"--panel","slp-control"))
    if ((opened.get("pluginKey"),opened.get("kind"),opened.get("panelId")) != (KEY,"panel","slp-control")
            or restore_fixture_window(pid,env) is None or not identity()):
        return "AT_SPI_JOURNAL_PANEL_UNCONFIRMED"
    try:
        reply = subprocess.run(["/usr/bin/python3","-B","-E","-s","-X","utf8","-m",
                                "scripts.probe_orca_linux_run_journal",str(pid),run,neighbor],
                               cwd=Path(__file__).resolve().parent.parent,env=env,
                               stdin=subprocess.DEVNULL,capture_output=True,timeout=85,check=False)
    except (OSError,subprocess.SubprocessError):
        return "AT_SPI_JOURNAL_READER_FAILED"
    if not identity():
        return "AT_SPI_JOURNAL_SCOPE_CHANGED"
    if reply.returncode or len(reply.stdout)>64 or not reply.stdout.isascii():
        return "AT_SPI_JOURNAL_READER_FAILED"
    result = reply.stdout.strip().decode("ascii")
    if result==MATCHED:
        return None
    if READ_FAILURE.fullmatch(result) or result in {"AT_SPI_JOURNAL_CONFLICT",
                  "AT_SPI_JOURNAL_SELECTION_UNCONFIRMED","AT_SPI_JOURNAL_ACTION_UNCONFIRMED",
                  "AT_SPI_JOURNAL_OBSERVATION_FAILED","AT_SPI_JOURNAL_UNAVAILABLE"}:
        return result
    return "AT_SPI_JOURNAL_READER_FAILED"


if __name__=="__main__":
    try:
        p, r, n, *options = sys.argv[1:]
        if len(options) > 1 or options and (n != r or options[0] not in {"BLOCKED", "READY"}):
            raise ValueError
        if not UUID.fullmatch(r) or not UUID.fullmatch(n) or (r==n and not options) or int(p)<1:
            raise ValueError
        print(read_owned_tree(int(p),r,n,dependency_phase=options[0] if options else None))
    except (ImportError,ValueError):
        print("AT_SPI_JOURNAL_UNAVAILABLE")
