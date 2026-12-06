from pathlib import Path
import tempfile
import unittest

from dreaming_slp.bridge import dispatch
from dreaming_slp.kernel import Kernel
from dreaming_slp.store import Principal, Rejected, Store


class RoleProfilesTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(Path(tmp.name) / "db.sqlite")
        self.kernel = Kernel(self.store)
        self.runs = ("run/A","run/B")
        self.grants = frozenset(f"{grant}@{stream}" for stream in self.runs
                                for grant in ("CreateRun","StopRun","read","role_profile.read","role_profile.write"))
        self.actor = Principal("human",self.grants)
        for run in ("A","B"):
            self.kernel.command(self.actor,run,"CreateRun",{"version":0,"generation":1,"key":"create",
                "payload":{"objective":"Profile scope fixture","lead":"L","supervisor":"S"}})
        self.catalog = lambda: [{"model":"fixture-a","efforts":["low","high"]}]
        self.body = {"role":"peer","model":"fixture-a","effort":"high","revision":0,
                     "storeInstance":self.read()["storeInstance"],"generation":1}

    def call(self, operation, stream, body, *, actor=None, host=None):
        return dispatch(self.store,actor or self.actor,{"schemaVersion":1,"stream":stream,
                        "operation":operation,"body":body},model_catalog_host=host)

    def read(self, stream="run/A"):
        return self.call("ReadRoleProfiles",stream,{})

    def save(self, body, *, host=None, actor=None):
        return self.call("SaveRoleProfile","run/A",body,host=host,actor=actor)

    def test_exact_pair_persists_by_run_and_role_but_effective_model_is_unknown(self):
        self.assertTrue(self.read()["editable"])
        row = self.save(self.body,host=self.catalog)
        self.assertEqual(row,{"role":"peer","revision":1,"effective":None,
                              "requested":{"provider":"codex","model":"fixture-a","effort":"high"}})
        self.store = Store(self.store.path,initialize=False)
        self.assertEqual(self.read()["roles"][2],row)
        self.assertIsNone(self.read()["roles"][0]["requested"])
        self.assertIsNone(self.read("run/B")["roles"][2]["requested"])
        self.assertEqual(self.save({**self.body,"revision":1},host=self.catalog),row)
        # The Kernel work timeline is independent of local preferences.
        self.assertEqual(self.store.snapshot(self.actor,"run/A")["sequence"],1)

    def test_bad_capability_unknown_and_stale_revision_leave_old_settings(self):
        old = self.save(self.body,host=self.catalog)
        with self.assertRaisesRegex(Rejected,"PROFILE_CHANGED"):
            self.save(self.body,host=self.catalog)
        for opts, error in ((self.catalog,"MODEL_EFFORT_UNSUPPORTED"),(None,"MODEL_CATALOG_UNCONFIRMED")):
            with self.assertRaisesRegex(Rejected,error):
                self.save({**self.body,"revision":1,"effort":"max"},host=opts)
        self.assertEqual(self.read()["roles"][2],old)

    def test_foreign_and_restore_fail_before_native_probe(self):
        def must_not_call():
            raise AssertionError("unauthorized probe")
        with self.assertRaisesRegex(Rejected,"SCOPE_DENIED"):
            self.save(self.body,host=must_not_call,actor=Principal("foreign",self.grants))
        self.store.rotate_restored_instance(Principal("maintenance",frozenset({"checkpoint.restore@system"})))
        with self.assertRaisesRegex(Rejected,"STORE_INSTANCE_CHANGED"):
            self.save(self.body,host=must_not_call)

    def test_during_native_read_stop_and_competing_save_are_rechecked(self):
        def compete():
            self.save({**self.body,"effort":"low"},host=self.catalog)
            return self.catalog()
        with self.assertRaisesRegex(Rejected,"PROFILE_CHANGED"):
            self.save(self.body,host=compete)
        def stop():
            self.kernel.command(self.actor,"A","StopRun",{"version":1,"generation":1,"key":"stop","payload":{}})
            return self.catalog()
        with self.assertRaisesRegex(Rejected,"STALE_GENERATION"):
            self.save({**self.body,"revision":1},host=stop)
        self.assertFalse(self.read()["editable"])
        self.assertEqual(self.read()["roles"][2]["requested"]["effort"],"low")
