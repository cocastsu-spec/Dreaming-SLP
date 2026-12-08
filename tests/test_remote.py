from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
import tempfile
import unittest

from dreaming_slp.remote import Remote, Target
from dreaming_slp.store import Principal, Rejected, Store


HOST_RIGHTS = {"remote.admin@host/H", "remote.publish@host/H", "remote.dispatch@host/H",
               "remote.input-admin@host/H"}
VIEW = {"session.view", "screen.view"}
CONTROL = VIEW | {"session.stop", "screen.input"}
IDENTITY = "a" * 64


class RemoteTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "remote.sqlite"
        self.remote = Remote(Store(self.path))
        self.owner = Principal("owner", frozenset(HOST_RIGHTS))
        self.mobile = Principal("mobile", frozenset({"remote.connect@host/H"}))
        self.desktop = Principal("secondClient", frozenset({"remote.connect@host/H"}))
        self.target = Target("R", "P", "launch1", 1, "nativeThread1")
        self.remote.register_host(self.owner, "H", IDENTITY)
        self.route("lan", healthy=True)
        self.route("relay", healthy=True)
        self.remote.pair(self.owner, "H", self.mobile.subject, CONTROL)
        self.remote.pair(self.owner, "H", self.desktop.subject, VIEW)
        self.remote.publish(self.owner, "H", self.target, cursor=20)

    def route(self, route, *, healthy):
        self.remote.configure_route(self.owner, "H", route, transport=route,
                                    priority=1 if route == "lan" else 3, healthy=healthy)

    def attach(self, who=None, route="lan", *, cursor=5, fingerprint=IDENTITY):
        return self.remote.attach(who or self.mobile, "H", route, self.target,
                                  authenticated_host=fingerprint, cursor=cursor)

    def test_native_remote_stop_routes_once_to_exact_kernel_attempt(self):
        self.verify_kernel_remote_stop(matching=True)

    def test_remote_stop_with_unverified_native_readback_remains_uncertain(self):
        self.verify_kernel_remote_stop(matching=False)

    def verify_kernel_remote_stop(self, *, matching):
        from dreaming_slp.dispatch import Dispatcher, NativeTargetStop
        from dreaming_slp.kernel import Kernel
        from dreaming_slp.native_registry import NativeRegistry, NativeTarget
        from dreaming_slp.remote import target_for_native

        store = self.remote.store
        kernel = Kernel(store)
        lead = Principal("lead",frozenset({"StopPeer@run/R"}))
        host = Principal("host",self.owner.grants | {"native.resolve@run/R","native.bind@run/R","native.host@host/H"})
        viewer = Principal("observer",frozenset({"read@run/R"}))
        commands = [
            ("owner","CreateRun",dict(lead="lead",supervisor="supervisor",objective="fixture")),
        ]
        for task, peer in (("job","P"),("neighbor","other")):
            commands += [
                ("lead","AddTask",dict(taskId=task,criteria=["fixture"],
                    contract={"goal":"fixture","scope":"fixture","output":"receipt"})),
                ("lead","Assign",dict(taskId=task,peer=peer,reviewer="reviewer",worktree="tree-"+task)),
                ("adapter","ConfirmNativeBinding",dict(taskId=task,peer=peer,provider="codex",attempt=1,
                    worktree="tree-"+task,thread="thread-"+task)),
            ]
        for version,(subject,operation,body) in enumerate(commands):
            kernel.command(Principal(subject,frozenset({operation+"@run/R"})), "R", operation,
                           {"version":version,"generation":1,"key":"fixture-"+str(version),"payload":body})
        primary=NativeTarget("R","job","P","tree-job","H","paseo","codex","agent-A","thread-job",1,1)
        other=NativeTarget("R","neighbor","other","tree-neighbor","H","paseo","codex","agent-B","thread-neighbor",1,1)
        registry=NativeRegistry(store)
        registry.bind(host,primary)
        registry.bind(host,other)
        target=target_for_native(primary,generation=2)
        self.remote.publish(self.owner,"H",target,cursor=21)
        lan=self.remote.attach(self.mobile,"H","lan",target,authenticated_host=IDENTITY,cursor=20)["connection"]
        self.assertEqual(self.remote.request_stop(self.mobile,"H",lan,"exact")["state"],"pending")
        self.route("lan",healthy=False)
        relay=self.remote.attach(self.mobile,"H","relay",target,authenticated_host=IDENTITY,cursor=20)["connection"]
        self.assertEqual(self.remote.request_stop(self.mobile,"H",relay,"exact")["state"],"pending")
        with self.assertRaisesRegex(Rejected,"^KERNEL_STOP_REQUIRED$"):
            self.remote.claim_stop(host,"H","exact")
        for candidate in (other,replace(primary,attempt=2),replace(primary,thread="wrong")):
            with self.subTest(candidate=candidate), self.assertRaisesRegex(Rejected,"^STALE_TARGET$"):
                self.remote.enqueue_kernel_stop(host,lead,"H","exact",candidate)
        with self.assertRaisesRegex(Rejected,"^SCOPE_DENIED$"):
            self.remote.enqueue_kernel_stop(host,Principal("reviewer",lead.grants),"H","exact",primary)
        with ThreadPoolExecutor(max_workers=2) as pool:
            receipts=list(pool.map(lambda _: Remote(Store(self.path)).enqueue_kernel_stop(host,lead,"H","exact",primary),
                                   range(2)))
        self.assertEqual(receipts,[{"operationId":"exact","state":"kernel_queued"}]*2)
        reopened=Remote(Store(self.path))
        self.assertEqual(reopened.stop_status(self.mobile,"H","exact")["state"],"kernel_queued")
        snapshot=Store(self.path).snapshot(viewer,"run/R")
        self.assertFalse(snapshot["state"]["stopped"])
        self.assertEqual(snapshot["state"]["tasks"]["job"]["status"],"STOPPING")
        self.assertEqual(snapshot["state"]["tasks"]["neighbor"]["status"],"IN_PROGRESS")
        with self.remote.store.read_snapshot() as db:
            linked,=db.execute("SELECT effect FROM remote_kernel_stop").fetchall()
            self.assertEqual(db.execute("SELECT state FROM effects WHERE id=?",(linked[0],)).fetchone()[0],"pending")
            self.assertEqual(db.execute("SELECT COUNT(*) FROM events WHERE event='StopPeer'").fetchone()[0],1)
        dispatcher = Dispatcher(Store(self.path))
        worker = Principal("worker",frozenset({"dispatch@run/R","ConfirmPeerStop@run/R",
                           "native.stop@run/R","native.host@host/H"}))
        self.assertEqual(dispatcher.stop_peer_once(worker,"R",lambda _: self.fail("legacy adapter called")),
                         {"status":"idle"})
        observed = []
        def fixture_ack(native,effect,generation):
            observed.append(native)
            return NativeTargetStop(effect,generation,native if matching else other,True)
        self.assertEqual(dispatcher.stop_registered_peer_once(worker,"R",fixture_ack)["status"],
                         "applied" if matching else "uncertain")
        want = "acknowledged" if matching else "uncertain"
        self.assertEqual(reopened.stop_status(self.mobile,"H","exact")["state"],want)
        self.assertEqual(self.remote.request_stop(self.mobile,"H",relay,"exact")["state"],want)
        self.assertEqual(reopened.enqueue_kernel_stop(host,lead,"H","exact",primary)["state"],want)
        self.assertEqual(dispatcher.stop_registered_peer_once(worker,"R",fixture_ack),{"status":"idle"})
        self.assertEqual(observed,[primary])
        snap=store.snapshot(viewer,"run/R")["state"]["tasks"]
        self.assertEqual(snap["job"]["status"],"STOPPED" if matching else "STOPPING")
        self.assertEqual(snap["neighbor"]["status"],"IN_PROGRESS")
        self.remote.revoke(self.owner,"H",self.mobile.subject)
        with self.assertRaisesRegex(Rejected,"^SCOPE_DENIED$"):
            reopened.stop_status(self.mobile,"H","exact")

    def test_m09_t01_scoped_route_change_stable_binding_and_cursor(self):
        current = self.attach()
        self.assertEqual([r["id"] for r in self.remote.routes(self.mobile, "H")], ["lan", "relay"])
        self.route("lan", healthy=False)
        with self.assertRaisesRegex(Rejected, "ROUTE_OFFLINE"):
            self.attach()
        with self.assertRaisesRegex(Rejected, "HOST_IDENTITY_MISMATCH"):
            self.attach(route="relay", fingerprint="b" * 64)
        with self.assertRaisesRegex(Rejected, "INVALID_CURSOR"):
            self.attach(route="relay", cursor=21)
        self.remote.publish(self.owner, "H", self.target, cursor=21)
        changed = self.attach(route="relay", cursor=20)
        self.assertEqual(changed["target"], current["target"])
        self.assertEqual((changed["host"], changed["resumeAfter"], changed["latest"]), ("H", 20, 21))
        with self.assertRaisesRegex(Rejected, "CONNECTION_STALE"):
            self.remote.request_stop(self.mobile, "H", current["connection"], "stop1")

    def test_m09_t02_dedup_receipt_and_crash_uncertainty(self):
        lan = self.attach()["connection"]
        self.route("lan", healthy=False)
        first = self.remote.request_stop(self.mobile, "H", lan, "op")
        self.assertEqual(first["state"], "pending")
        relay = self.attach(route="relay")["connection"]
        self.assertEqual(self.remote.request_stop(self.mobile, "H", relay, "op"), first)
        with ThreadPoolExecutor(2) as threads:
            receipts = list(threads.map(lambda _: self.remote.claim_stop(self.owner, "H", "op"), range(2)))
        receipt, = [r for r in receipts if r]
        self.assertEqual(receipt["target"]["peer"], "P")
        self.remote = Remote(Store(self.path))
        self.assertIsNone(self.remote.claim_stop(self.owner, "H", "op"))
        self.assertEqual(self.remote.stop_status(self.mobile, "H", "op")["state"], "uncertain")
        with self.assertRaisesRegex(Rejected, "RECEIPT_MISMATCH"):
            self.remote.complete_stop(self.owner, "H", "op", receipt["claim"], replace(self.target, peer="different"), confirmed=True)
        self.assertEqual(self.remote.complete_stop(self.owner, "H", "op", receipt["claim"], self.target, confirmed=True),
                         "acknowledged")
        self.assertEqual(self.remote.request_stop(self.mobile, "H", relay, "op")["state"], "acknowledged")
        with self.assertRaisesRegex(Rejected, "SCOPE_DENIED"):
            self.remote.stop_status(self.desktop, "H", "op")

    def test_session_status_preserves_cursor_without_reviving_an_offline_route(self):
        lan = self.attach()["connection"]
        first = self.remote.session_status(self.mobile,"H",lan,seen_cursor=18)
        self.assertEqual(first,{"run":"R","peer":"P","route":"lan","routeState":"recorded_available",
                                "seenCursor":18,"latestCursor":20})
        self.assertNotIn(self.target.thread,repr(first))
        with self.assertRaisesRegex(Rejected,"^INVALID_CURSOR$"):
            self.remote.session_status(self.mobile,"H",lan,seen_cursor=21)
        with self.assertRaisesRegex(Rejected,"^CONNECTION_STALE$"):
            self.remote.session_status(self.desktop,"H",lan,seen_cursor=18)
        self.route("lan",healthy=False)
        self.remote.publish(self.owner,"H",self.target,cursor=23)
        self.route("lan",healthy=True)
        offline = self.remote.session_status(self.mobile,"H",lan,seen_cursor=20)
        self.assertEqual((offline["routeState"],offline["latestCursor"]),("reattach_required",None))
        relay = self.attach(route="relay",cursor=20)["connection"]
        self.assertEqual(self.remote.session_status(self.mobile,"H",relay,seen_cursor=20)["latestCursor"],23)
        with self.assertRaisesRegex(Rejected,"^CONNECTION_STALE$"):
            self.remote.session_status(self.mobile,"H",lan,seen_cursor=20)
        self.remote.publish(self.owner,"H",replace(self.target,launch="launch2",generation=2,thread="thread2"),
                            cursor=24)
        with self.assertRaisesRegex(Rejected,"^STALE_TARGET$"):
            self.remote.session_status(self.mobile,"H",relay,seen_cursor=23)
        self.remote.revoke(self.owner,"H",self.mobile.subject)
        with self.assertRaisesRegex(Rejected,"^SCOPE_DENIED$"):
            self.remote.session_status(self.mobile,"H",relay,seen_cursor=23)

    def test_status_reads_last_committed_observation_without_own_writer_lock(self):
        conn = self.attach()["connection"]
        self.remote.observe_focus(self.owner,"H","fixtureEditor")
        self.remote.request_stop(self.mobile,"H",conn,"read-stop")
        store = Store(self.path,initialize=False)
        with store.transaction() as writer:
            writer.execute("UPDATE remote_route SET healthy=0 WHERE id='lan'")
            writer.execute("UPDATE remote_stop SET state='uncertain' WHERE id='read-stop'")
            writer.execute("UPDATE remote_focus SET surface=NULL,seq=2 WHERE host='H'")
            reader = Remote(store,initialize=False)
            self.assertEqual(reader.routes(self.mobile,"H")[0]["healthy"],1)
            self.assertEqual(reader.session_status(self.mobile,"H",conn,seen_cursor=20)["latestCursor"],20)
            self.assertEqual(reader.view_screen(self.mobile,"H",conn),{"surface":"fixtureEditor","seq":1})
            self.assertEqual(reader.stop_status(self.mobile,"H","read-stop")["state"],"pending")
        self.assertEqual(reader.session_status(self.mobile,"H",conn,seen_cursor=20)["routeState"],"reattach_required")
        self.assertEqual(reader.stop_status(self.mobile,"H","read-stop")["state"],"uncertain")

    def test_stop_for_relaunched_target_is_not_claimed(self):
        conn = self.attach()["connection"]
        self.remote.request_stop(self.mobile, "H", conn, "op")
        new = replace(self.target, launch="launch2", generation=2, thread="thread2")
        self.remote.publish(self.owner, "H", new, cursor=21)
        self.assertIsNone(self.remote.claim_stop(self.owner, "H", "op"))
        self.assertEqual(self.remote.stop_status(self.mobile, "H", "op")["state"], "stale")
        with self.assertRaisesRegex(Rejected, "STALE_TARGET"):
            self.remote.request_stop(self.mobile, "H", conn, "later")

    def test_run_scoped_pairing_survives_reconnect_and_denies_neighbor(self):
        neighbor = replace(self.target, run="Other")
        self.remote.publish(self.owner, "H", neighbor, cursor=20)
        rights = {"session.view", "session.stop"}
        epoch = self.remote.pair(self.owner, "H", self.mobile.subject, rights, run="R")
        lan = self.attach()
        self.route("lan", healthy=False)
        pending = self.remote.request_stop(self.mobile, "H", lan["connection"], "runStop")
        self.remote = Remote(Store(self.path))
        self.assertEqual(self.remote.pair(self.owner, "H", self.mobile.subject, rights), epoch)
        relay = self.attach(route="relay")
        self.assertEqual(relay["target"], lan["target"])
        self.assertEqual(self.remote.request_stop(self.mobile, "H", relay["connection"], "runStop"), pending)
        with self.assertRaisesRegex(Rejected, "SCOPE_DENIED"):
            self.remote.attach(self.mobile, "H", "relay", neighbor, authenticated_host=IDENTITY, cursor=5)
        with self.assertRaisesRegex(Rejected, "INVALID_GRANTS"):
            self.remote.pair(self.owner, "H", self.mobile.subject, CONTROL)
        self.assertEqual(self.remote.pair(self.owner, "H", self.mobile.subject, rights, run="Other"), epoch + 1)
        self.assertIsNone(self.remote.claim_stop(self.owner, "H", "runStop"))
        with self.assertRaisesRegex(Rejected, "NOT_FOUND"):
            self.remote.stop_status(self.mobile, "H", "runStop")
        with self.assertRaisesRegex(Rejected, "CONNECTION_STALE"):
            self.remote.request_stop(self.mobile, "H", relay["connection"], "late")
        with self.assertRaisesRegex(Rejected, "SCOPE_DENIED"):
            self.attach(route="relay")
        fresh = self.remote.attach(self.mobile, "H", "relay", neighbor, authenticated_host=IDENTITY, cursor=5)
        self.assertEqual(fresh["target"]["run"], "Other")

    def test_legacy_pair_schema_preserves_existing_host_pairing(self):
        store = Store(self.path)
        with store.transaction() as db:
            db.execute("ALTER TABLE remote_pair DROP COLUMN run_scope")
        self.remote = Remote(store)
        self.assertEqual(self.remote.pair(self.owner, "H", self.mobile.subject, CONTROL), 1)
        self.assertEqual(self.attach()["target"]["run"], "R")

    def test_revoked_pair_is_denied_on_healthy_routes_despite_independent_pair(self):
        rights = {"session.view", "session.stop"}
        neighbor = replace(self.target, run="Other", thread="otherThread")
        self.remote.publish(self.owner, "H", neighbor, cursor=20)
        self.remote.pair(self.owner, "H", self.mobile.subject, rights, run="R")
        self.remote.pair(self.owner, "H", self.desktop.subject, rights, run="Other")
        self.route("lan", healthy=False)
        with self.assertRaisesRegex(Rejected, "^ROUTE_OFFLINE$"):
            self.attach()
        self.route("lan", healthy=True)
        conn = self.attach()["connection"]
        self.remote.request_stop(self.mobile, "H", conn, "revokedStop")
        self.remote.revoke(self.owner, "H", self.mobile.subject)
        self.remote = Remote(Store(self.path))

        other = self.remote.attach(self.desktop, "H", "relay", neighbor,
                                   authenticated_host=IDENTITY, cursor=5)
        self.assertEqual(other["target"]["run"], "Other")
        self.assertTrue(all(row["healthy"] for row in self.remote.routes(self.desktop, "H")))
        for route in ("lan", "relay"):
            with self.subTest(route=route):
                with self.assertRaisesRegex(Rejected, "^SCOPE_DENIED$"):
                    self.attach(route=route)
                with self.assertRaisesRegex(Rejected, "^SCOPE_DENIED$"):
                    self.attach(self.desktop, route=route)
        with self.assertRaisesRegex(Rejected, "^SCOPE_DENIED$"):
            self.remote.request_stop(self.mobile, "H", conn, "revokedStop")
        with self.assertRaisesRegex(Rejected, "^SCOPE_DENIED$"):
            self.remote.request_stop(self.desktop, "H", other["connection"], "revokedStop")
        self.assertIsNone(self.remote.claim_stop(self.owner, "H", "revokedStop"))
        self.remote.request_stop(self.desktop, "H", other["connection"], "otherStop")
        allowed = self.remote.claim_stop(self.owner, "H", "otherStop")
        self.assertEqual(allowed["target"], other["target"])

    def test_m09_t03_view_input_takeover_and_no_replay(self):
        viewer = self.attach(self.desktop)["connection"]
        control = self.attach()["connection"]
        self.remote.observe_focus(self.owner, "H", "fixtureEditor")
        self.assertEqual(self.remote.view_screen(self.desktop, "H", viewer)["surface"], "fixtureEditor")
        with self.assertRaisesRegex(Rejected, "SCOPE_DENIED"):
            self.remote.grant_input(self.owner, self.desktop, "H", viewer,
                                    surface="fixtureEditor", now=100, ttl_ms=100)
        with self.assertRaisesRegex(Rejected, "SCOPE_DENIED"):
            self.remote.grant_input(self.mobile, self.mobile, "H", control,
                                    surface="fixtureEditor", now=100, ttl_ms=100)
        lease = self.remote.grant_input(self.owner, self.mobile, "H", control,
                                        surface="fixtureEditor", now=100, ttl_ms=100)
        def permit(step):
            return self.remote.input_permit(self.mobile, "H", control, lease, surface="fixtureEditor", step=step, now=101)
        self.assertEqual(permit(1)["state"], "permitted_not_executed")
        with self.assertRaisesRegex(Rejected, "STEP_OUT_OF_ORDER"):
            permit(1)
        self.remote.take_over(self.owner, "H")
        with self.assertRaisesRegex(Rejected, "LEASE_INACTIVE"):
            permit(2)

    def test_m09_t04_focus_change_and_device_revocation(self):
        conn = self.attach()["connection"]
        self.remote.observe_focus(self.owner, "H", "fixtureEditor")
        lease = self.remote.grant_input(self.owner, self.mobile, "H", conn,
                                       surface="fixtureEditor", now=100, ttl_ms=100)
        self.remote.observe_focus(self.owner, "H", "otherWindow")
        with self.assertRaisesRegex(Rejected, "LEASE_INACTIVE"):
            self.remote.input_permit(self.mobile, "H", conn, lease, surface="fixtureEditor", step=1, now=101)
        self.remote.revoke(self.owner, "H", self.mobile.subject)
        with self.assertRaisesRegex(Rejected, "SCOPE_DENIED"):
            self.attach(route="relay")
        self.remote.pair(self.owner, "H", self.mobile.subject, CONTROL)
        with self.assertRaisesRegex(Rejected, "CONNECTION_STALE"):
            self.remote.input_permit(self.mobile, "H", conn, lease, surface="fixtureEditor", step=1, now=102)

    def test_m09_t05_disconnect_preserves_host_timeline_not_input_identity(self):
        conn = self.attach()["connection"]
        self.remote.observe_focus(self.owner, "H", "fixtureEditor")
        lease = self.remote.grant_input(self.owner, self.mobile, "H", conn,
                                       surface="fixtureEditor", now=100, ttl_ms=100)
        self.remote.disconnect(self.mobile, "H", conn)
        self.remote.publish(self.owner, "H", self.target, cursor=40)
        other = self.attach(self.desktop, route="relay", cursor=20)
        self.assertEqual((other["resumeAfter"], other["latest"], other["target"]["thread"]),
                         (20, 40, "nativeThread1"))
        with self.assertRaisesRegex(Rejected, "SCOPE_DENIED"):
            self.remote.input_permit(self.desktop, "H", other["connection"], lease,
                                     surface="fixtureEditor", step=1, now=101)

    def test_observed_input_expiry_is_terminal_after_restart_and_clock_rollback(self):
        conn = self.attach()["connection"]
        self.remote.observe_focus(self.owner, "H", "fixtureEditor")
        lease = self.remote.grant_input(self.owner,self.mobile,"H",conn,
                                        surface="fixtureEditor",now=100,ttl_ms=10)
        self.remote.input_permit(self.mobile,"H",conn,lease,surface="fixtureEditor",step=1,now=105)
        with self.assertRaisesRegex(Rejected,"^LEASE_INACTIVE$"):
            self.remote.input_permit(self.mobile,"H",conn,lease,surface="fixtureEditor",step=2,now=110)
        reopened = Remote(Store(self.path))
        with self.assertRaisesRegex(Rejected,"^LEASE_INACTIVE$"):
            reopened.input_permit(self.mobile,"H",conn,lease,surface="fixtureEditor",step=2,now=106)
        fresh = reopened.grant_input(self.owner,self.mobile,"H",conn,
                                     surface="fixtureEditor",now=106,ttl_ms=10)
        self.assertNotEqual(fresh,lease)
        self.assertEqual(reopened.input_permit(self.mobile,"H",conn,fresh,surface="fixtureEditor",step=1,
                                                now=107)["state"],"permitted_not_executed")

    def test_input_clock_goes_back_after_last_authorized_step(self):
        conn = self.attach()["connection"]
        self.remote.observe_focus(self.owner, "H", "fixtureEditor")
        lease = self.remote.grant_input(self.owner,self.mobile,"H",conn,
                                        surface="fixtureEditor",now=100,ttl_ms=10)
        self.remote.input_permit(self.mobile,"H",conn,lease,surface="fixtureEditor",step=1,now=103)
        for now in (102,104):
            with self.subTest(now=now), self.assertRaisesRegex(Rejected,"^LEASE_INACTIVE$"):
                self.remote.input_permit(self.mobile,"H",conn,lease,surface="fixtureEditor",step=2,now=now)

    def test_legacy_remote_input_lease_needs_fresh_owner_authorization(self):
        conn = self.attach()["connection"]
        self.remote.observe_focus(self.owner,"H","fixtureEditor")
        lease = self.remote.grant_input(self.owner,self.mobile,"H",conn,
                                        surface="fixtureEditor",now=100,ttl_ms=10)
        with self.remote.store.transaction() as db:
            db.execute("ALTER TABLE remote_lease DROP COLUMN last_observed")
        reopened = Remote(Store(self.path))
        with reopened.store.read_snapshot() as db:
            self.assertEqual(db.execute("SELECT active FROM remote_lease").fetchone()[0],0)
        with self.assertRaisesRegex(Rejected,"^LEASE_INACTIVE$"):
            reopened.input_permit(self.mobile,"H",conn,lease,surface="fixtureEditor",step=1,now=101)
        self.assertEqual(reopened.view_screen(self.mobile,"H",conn)["surface"],"fixtureEditor")

    def test_timeout_and_recovered_route_require_new_authorization(self):
        conn = self.attach()["connection"]
        self.remote.observe_focus(self.owner, "H", "fixtureEditor")
        lease = self.remote.grant_input(self.owner, self.mobile, "H", conn,
                                       surface="fixtureEditor", now=100, ttl_ms=2)
        with self.assertRaisesRegex(Rejected, "LEASE_INACTIVE"):
            self.remote.input_permit(self.mobile, "H", conn, lease, surface="fixtureEditor", step=1, now=102)
        self.route("lan", healthy=False)
        self.route("lan", healthy=True)
        with self.assertRaisesRegex(Rejected, "ROUTE_OFFLINE"):
            self.remote.view_screen(self.mobile, "H", conn)
        self.assertEqual(self.remote.view_screen(self.mobile, "H", self.attach()["connection"])["surface"], "fixtureEditor")
