from subprocess import CompletedProcess
from unittest import TestCase

from scripts.probe_orca_x11_window import minimize_fixture_window


class X11WindowTests(TestCase):
    def test_only_unique_bound_xid_is_minimized_on_fixture_display(self):
        for second_owner in (77, 42):
            env = {"DISPLAY": ":241", "XAUTHORITY": "/private/fixture.xauth"}
            invoked = []

            def run(argv, **kwargs):
                self.assertEqual(kwargs["env"], env)
                if argv[0] == "/usr/bin/xdotool":
                    invoked.append(argv[2])
                    data = ""
                elif "_NET_CLIENT_LIST" in argv:
                    data = "_NET_CLIENT_LIST(WINDOW): window id # 0x10, 0x20"
                elif "_NET_WM_PID" in argv:
                    data = f"_NET_WM_PID(CARDINAL) = {42 if argv[2] == '16' else second_owner}"
                else:
                    data = f"WM_STATE(WM_STATE):\n\t\twindow state: {'Iconic' if invoked else 'Normal'}\n"
                return CompletedProcess(argv, 0, data.encode(), b"")

            self.assertEqual(minimize_fixture_window(42, env, run=run), second_owner != 42)
            self.assertEqual(invoked, ["16"] if second_owner != 42 else [])

    def test_never_queries_non_local_display(self):
        self.assertFalse(minimize_fixture_window(42, {"DISPLAY": "remote:0", "XAUTHORITY": "/fixture"},
                                                 run=lambda *_: self.fail("must not open nonlocal displays")))
