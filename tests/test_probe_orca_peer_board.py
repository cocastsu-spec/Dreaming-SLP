from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from scripts import probe_orca_folder_goal as proof

RUN, OTHER = "11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222"


class InstalledPeerBoardFixtureTests(unittest.TestCase):
    def test_scoped_twenty_peer_seed_and_mutation_rejection(self):
        for issue in (None, "UIA_PEER_BOARD_ROWS_UNCONFIRMED", "mutated"):
            with self.subTest(issue=issue), TemporaryDirectory() as temp:
                store = proof.Store(Path(temp)/"fixture.sqlite")
                kernel = proof.Kernel(store)

                def write(key, operation, version, payload):
                    principal = proof.Principal("human", frozenset({operation+"@run/"+key}))
                    return kernel.command(principal, key, operation, {"key": operation,
                        "version": version, "generation": 1, "payload": payload})

                for key in (RUN, OTHER):
                    write(key, "CreateRun", 0, {"lead": "lead", "supervisor": "sup", "objective": "fixture"})
                owner = proof.Principal("human", frozenset("read@run/"+key for key in (RUN, OTHER)))

                def observe(run, neighbor, stage, sequence):
                    self.assertEqual((run, neighbor, stage, sequence), (RUN, OTHER, proof.PEER_BOARD, 41))
                    first, second = (store.snapshot(owner, "run/"+key, owner_only=True) for key in (run, neighbor))
                    self.assertEqual(len(first["state"]["tasks"]), 20)
                    self.assertEqual(second["state"]["tasks"], {})
                    if issue == "mutated":
                        write(OTHER, "StopRun", 1, {})
                    return issue

                result = proof.exercise_peer_board(store, RUN, OTHER, observe)
                self.assertEqual(result, proof.PEER_BOARD_PASS if issue is None else (
                    "PEER_BOARD_READ_MUTATED_RUN" if issue == "mutated" else "PEER_BOARD_"+issue))
