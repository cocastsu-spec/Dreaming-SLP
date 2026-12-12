from subprocess import CompletedProcess
import unittest
from unittest.mock import patch

from scripts import probe_orca_linux_file_view as fixture
from scripts.probe_orca_folder_file_view import TREE_ONLY


RUN = "abcdef01-2345-4678-aaaa-123456abcdef"
NEIGHBOR = "abcdef01-2345-4678-aaaa-654321abcdef"


class LinuxFileViewAccessibilityTests(unittest.TestCase):
    def test_open_control_requires_exact_visible_run_and_separates_readiness_failures(self):
        selected = (RUN+fixture.ACTIVE_RUN,True,True)
        neighbor = (NEIGHBOR,True,True)
        ready = (fixture.VIEW_BUTTON,True,True)
        prefix = [selected,neighbor]

        def read(nodes):
            return fixture.read_control(nodes,fixture.VIEW_BUTTON,RUN,NEIGHBOR,
                                        get_name=lambda n:n[0],is_button=lambda n:n[1],enabled=lambda n:n[2])

        self.assertEqual(read([*prefix,ready]),(None,ready))
        self.assertEqual(read([ready]),("AT_SPI_RUN_SELECTION_PENDING",None))
        self.assertEqual(read([selected,neighbor,ready,ready]),("AT_SPI_CONTROL_AMBIGUOUS",None))
        self.assertEqual(read([selected,(NEIGHBOR+fixture.ACTIVE_RUN,True,True),ready]),
                         ("AT_SPI_CONTROL_FOREIGN_SELECTION",None))
        self.assertEqual(read(prefix),("AT_SPI_CONTROL_ABSENT",None))
        self.assertEqual(read([*prefix,(fixture.VIEW_BUTTON,False,True)]),("AT_SPI_CONTROL_WRONG_ROLE",None))
        self.assertEqual(read([*prefix,(fixture.VIEW_BUTTON,True,False)]),("AT_SPI_CONTROL_DISABLED",None))

    def test_exact_labels_require_scope_files_and_counts_without_neighbor(self):
        nodes = ["File Changes", f"Run {RUN} · Task same-task · Lần giao 1",
                 "Đã commit: 0 · Chưa commit: 2", "tệp chung SHAREDFILE.md", "dấu riêng ALPHAFILE.md"]

        def result(names, committed=0):
            return fixture.check_labels(names, RUN, NEIGHBOR, "ALPHAFILE", "BRAVOFILE", committed)

        self.assertIsNone(result(nodes))
        self.assertEqual(result(nodes, 2), "AT_SPI_SCOPE_LABELS_UNCONFIRMED")
        for i in range(3):
            self.assertEqual(result(nodes[:i] + nodes[i+1:]), "AT_SPI_SCOPE_LABELS_UNCONFIRMED")
        self.assertEqual(result([*nodes, f"Run {NEIGHBOR} · Task same-task · Lần giao 1"]), "AT_SPI_FOREIGN_OR_ERROR")
        self.assertEqual(result([*nodes, "missed BRAVOFILE.md"]), "AT_SPI_FOREIGN_OR_ERROR")
        self.assertEqual(result([*nodes, "Chưa có worktree của Task."]), "AT_SPI_FOREIGN_OR_ERROR")
        self.assertEqual(result([*nodes[:-1], "WRONGALPHAFILE.md"]), "AT_SPI_ROWS_UNCONFIRMED")

    def test_fallback_requires_fresh_unknown_and_refuses_conflicting_peer_or_status(self):
        row = f"peer-{RUN}:same-task: UNKNOWN · UNVERIFIED"
        time_label = fixture.PEER_TIME_PREFIX+"00:12:03 10/12/2026"
        unavailable = time_label+fixture.PEER_UNKNOWN_SUFFIX
        exact = [row, unavailable]
        self.assertIsNone(fixture.check_peer_fallback(exact,RUN,NEIGHBOR))
        self.assertEqual(fixture.check_peer_fallback([row],RUN,NEIGHBOR),
                         "AT_SPI_PEER_UNKNOWN_LABEL_UNCONFIRMED")
        self.assertIsNone(fixture.check_peer_fallback([unavailable],RUN,NEIGHBOR))
        self.assertIsNone(fixture.check_peer_fallback([row],RUN,NEIGHBOR,before=True))
        self.assertEqual(fixture.check_peer_fallback(exact,RUN,NEIGHBOR,before=True),
                         "AT_SPI_PEER_FALLBACK_STALE")
        for malformed in (fixture.PEER_UNKNOWN_SUFFIX,
                          fixture.PEER_TIME_PREFIX+"hư"+fixture.PEER_UNKNOWN_SUFFIX,
                          time_label+fixture.PEER_UNKNOWN_SUFFIX+" cũ"):
            self.assertEqual(fixture.check_peer_fallback([row,malformed],RUN,NEIGHBOR),
                             "AT_SPI_PEER_UNKNOWN_LABEL_UNCONFIRMED")
        for label in (f"peer-{NEIGHBOR}:same-task: UNKNOWN · UNVERIFIED",
                      time_label+fixture.PEER_RUNTIME_SUFFIX+"Peer không có lượt đang chạy",
                      time_label+fixture.PEER_RUNTIME_SUFFIX+"Peer đang chạy"):
            self.assertEqual(fixture.check_peer_fallback([*exact,label],RUN,NEIGHBOR),
                             "AT_SPI_FOREIGN_OR_ERROR")

    def test_post_action_read_reacquires_a_disappearing_tree_only(self):
        class BorrowExpired(Exception):
            pass

        read = unittest.mock.Mock(side_effect=(BorrowExpired(), ["scoped fixture"]))
        classify = unittest.mock.Mock(return_value=None)
        pause = unittest.mock.Mock()
        self.assertIsNone(fixture.observe_labels(read, classify, transient=BorrowExpired, attempts=3, pause=pause))
        self.assertEqual(read.call_count, 2)
        classify.assert_called_once_with(["scoped fixture"])
        pause.assert_called_once_with(.3)

        read = unittest.mock.Mock(side_effect=BorrowExpired)
        self.assertEqual(fixture.observe_labels(read, classify, transient=BorrowExpired, attempts=3,
                                               pause=lambda _: None), "AT_SPI_RESULT_TREE_UNAVAILABLE")
        self.assertEqual(read.call_count, 3)

        for problem in ("AT_SPI_FOREIGN_OR_ERROR", "AT_SPI_TREE_BOUNDS"):
            read = unittest.mock.Mock(return_value=["different fixture"])
            if problem == "AT_SPI_TREE_BOUNDS":
                read.side_effect = fixture.TreeBounds()
            self.assertEqual(fixture.observe_labels(read, lambda _: problem, transient=BorrowExpired,
                                                   attempts=3, pause=lambda _: None), problem)
            read.assert_called_once()

    def test_reads_only_owned_window_and_never_claims_viewport(self):
        opened = {"pluginKey": fixture.KEY, "kind": "panel", "panelId": "slp-control"}
        env = {"DBUS_SESSION_BUS_ADDRESS": "private"}
        with patch.object(fixture, "_rpc"), patch.object(fixture, "_ok", return_value=opened),              patch.object(fixture, "restore_fixture_window", return_value="123") as restore,              patch.object(fixture.subprocess, "run", return_value=CompletedProcess([], 0, b"AT_SPI_TREE_MATCHED\n")) as reader:
            observe = fixture.observer("cli", env, 9, identity=lambda: True)
            self.assertEqual(observe(0, RUN, NEIGHBOR, False), TREE_ONLY)
            restore.assert_called_once_with(9, env)
            args = reader.call_args.args[0]
            self.assertEqual(args[-6:-3], ["9", RUN, NEIGHBOR])
            reader.reset_mock()
            self.assertEqual(observe(0, RUN, RUN, False), "AT_SPI_SCOPE_UNCONFIRMED")
            restore.return_value = None
            self.assertEqual(observe(0, RUN, NEIGHBOR, False), "AT_SPI_WINDOW_UNCONFIRMED")
            reader.assert_not_called()
