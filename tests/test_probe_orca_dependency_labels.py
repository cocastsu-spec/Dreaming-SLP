import unittest

from scripts.probe_orca_dependency_labels import (
    BACKEND_UNVERIFIED, BLOCKED, READ, READY, observe_dependency,
)


class BrowserDependencyLabelsTests(unittest.TestCase):
    def observe(self, phase, views, dispatch=True):
        calls = []
        iterator = iter(views)
        state = set()

        def read():
            nonlocal state
            state = next(iterator, state)
            return state

        def press(label):
            calls.append(label)
            return dispatch

        result = observe_dependency("fixture", phase, read, press, pause=lambda _: None)
        return result, calls

    def test_each_stage_requires_exact_label_and_unverified_backend(self):
        selected = {"fixture (đang xem)"}
        for phase, label in (("BLOCKED", BLOCKED), ("READY", READY)):
            with self.subTest(phase=phase):
                self.assertEqual(
                    self.observe(phase, [selected, selected | {label},
                                         selected | {label, BACKEND_UNVERIFIED}]),
                    (f"BROWSER_DEPENDENCY_{phase}_OBSERVED", [READ]),
                )

    def test_stale_blocked_label_cannot_certify_ready(self):
        selected = {"fixture (đang xem)"}
        self.assertEqual(
            self.observe("READY", [selected, selected | {BLOCKED, READY, BACKEND_UNVERIFIED}]),
            ("BROWSER_DEPENDENCY_LABELS_UNCONFIRMED", [READ]),
        )

    def test_selection_and_single_dispatch(self):
        selected = {"fixture (đang xem)"}
        self.assertEqual(self.observe("BLOCKED", [{"neighbor (đang xem)"}]),
                         ("BROWSER_DEPENDENCY_SELECTION_UNCONFIRMED", []))
        self.assertEqual(self.observe("BLOCKED", [selected], False),
                         ("BROWSER_DEPENDENCY_READ_UNCONFIRMED", [READ]))
        self.assertEqual(self.observe("BLOCKED", [selected, {"neighbor (đang xem)"}]),
                         ("BROWSER_DEPENDENCY_SELECTION_CHANGED", [READ]))


class BrowserDependencyRegistryFixtureTests(unittest.TestCase):
    def test_exercise_checks_registry_through_real_bridge(self):
        from functools import partial
        import os
        from pathlib import Path
        import shutil
        from tempfile import TemporaryDirectory

        from dreaming_slp.plugins import Plugins
        from dreaming_slp.store import Principal, Store
        from scripts.probe_orca_folder_dependency import BROWSER, PASS, exercise, registry_request

        with TemporaryDirectory() as temp:
            path = Path(temp)
            directory = path / "fixture"
            runtime = directory / "runtime"
            runtime.mkdir(parents=True)
            source = Path(__file__).resolve().parent.parent / "dreaming_slp"
            shutil.copytree(source, runtime / "dreaming_slp", ignore=shutil.ignore_patterns("__pycache__"))
            data = path / "data"
            data.mkdir()
            store = Store(data / "dreaming-slp.sqlite")
            with store.read_snapshot() as db:
                instance = Store.instance(db)
            phases = []

            def observe(phase):
                phases.append(phase)
                owner = Principal("fixture-host", frozenset({"plugin.read@plugin/" + BROWSER}))
                state = Plugins(store).readiness(owner, BROWSER)
                self.assertEqual(state["backend"], "NOT_PROBED")
                if phase == "BLOCKED":
                    self.assertIsNone(state["active"])
                    self.assertEqual(state["candidate"]["blockedDependencies"], ["slp-runbox"])
                else:
                    self.assertIsNone(state["candidate"])
                    self.assertEqual(state["active"]["registry"], "DEPENDENCIES_READY")
                return f"BROWSER_DEPENDENCY_{phase}_OBSERVED"

            self.assertEqual(exercise(partial(registry_request, directory, data, os.environ.copy()),
                                      instance, observe), PASS)
            self.assertEqual(phases, ["BLOCKED", "READY"])
