"""M09 authority and receipt domain. No socket, capture, or input execution.

A trusted adapter supplies authenticated host identity and identity-bound
principals; window observations and time are host observations, not RPC
arguments copied from an untrusted client. Actual T3/Orca transports and
desktop effects are outside this module.
"""
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
import re
from uuid import uuid4

from .store import Rejected, Store, canonical


_ID = re.compile(r"[A-Za-z0-9_-]{1,100}\Z")
_FINGERPRINT = re.compile(r"[a-f0-9]{64}\Z")
_RIGHTS = frozenset({"session.view", "session.stop", "screen.view", "screen.input"})
_TRANSPORTS = frozenset({"lan", "private", "relay"})
_KEEP_RUN_SCOPE = object()


def _id(value):
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise Rejected("VALIDATION")
    return value


def _fingerprint(value):
    if not isinstance(value, str) or not _FINGERPRINT.fullmatch(value):
        raise Rejected("VALIDATION")
    return value


def _int(value, *, minimum=0):
    if type(value) is not int or not minimum <= value <= 2**63 - 1:
        raise Rejected("VALIDATION")
    return value


@dataclass(frozen=True)
class Target:
    run: str
    peer: str
    launch: str
    generation: int
    thread: str

    def encoded(self):
        for value in (self.run, self.peer, self.launch, self.thread):
            _id(value)
        _int(self.generation, minimum=1)
        return canonical(asdict(self))


_NATIVE_TARGET_PREFIX = "slp-native-"


def target_for_native(native, *, generation):
    """Pin a route-independent publication to one exact registered attempt."""
    from .native_registry import NativeTarget

    if type(native) is not NativeTarget:
        raise Rejected("VALIDATION")
    anchor = _NATIVE_TARGET_PREFIX + sha256(canonical(asdict(native)).encode("utf-8")).hexdigest()
    target = Target(native.run,native.peer,anchor,generation,native.thread)
    target.encoded()
    return target


class Remote:
    def __init__(self, store, *, initialize=True):
        self.store = store
        if not initialize:
            return
        with store.transaction() as db:
            for sql in (
                "CREATE TABLE IF NOT EXISTS remote_host(id TEXT PRIMARY KEY,fingerprint TEXT NOT NULL UNIQUE)",
                "CREATE TABLE IF NOT EXISTS remote_route(host TEXT,id TEXT,transport TEXT NOT NULL,priority INTEGER NOT NULL,healthy INTEGER NOT NULL,PRIMARY KEY(host,id))",
                "CREATE TABLE IF NOT EXISTS remote_pair(host TEXT,device TEXT,epoch INTEGER NOT NULL,rights TEXT NOT NULL,active INTEGER NOT NULL,PRIMARY KEY(host,device))",
                "CREATE TABLE IF NOT EXISTS remote_target(host TEXT,run TEXT,peer TEXT,binding TEXT NOT NULL,generation INTEGER NOT NULL,cursor INTEGER NOT NULL,PRIMARY KEY(host,run,peer))",
                "CREATE TABLE IF NOT EXISTS remote_connection(id TEXT PRIMARY KEY,host TEXT NOT NULL,device TEXT NOT NULL,epoch INTEGER NOT NULL,route TEXT NOT NULL,run TEXT NOT NULL,peer TEXT NOT NULL,binding TEXT NOT NULL,active INTEGER NOT NULL)",
                "CREATE INDEX IF NOT EXISTS remote_connection_live ON remote_connection(host,device,run,peer,active)",
                "CREATE TABLE IF NOT EXISTS remote_stop(host TEXT,id TEXT,device TEXT NOT NULL,epoch INTEGER NOT NULL,run TEXT NOT NULL,peer TEXT NOT NULL,binding TEXT NOT NULL,state TEXT NOT NULL,claim TEXT,PRIMARY KEY(host,id))",
                "CREATE TABLE IF NOT EXISTS remote_kernel_stop(host TEXT,id TEXT,store_instance TEXT NOT NULL,effect TEXT NOT NULL UNIQUE,PRIMARY KEY(host,id))",
                "CREATE TABLE IF NOT EXISTS remote_focus(host TEXT PRIMARY KEY,surface TEXT,seq INTEGER NOT NULL)",
                "CREATE TABLE IF NOT EXISTS remote_lease(host TEXT PRIMARY KEY,id TEXT UNIQUE NOT NULL,device TEXT NOT NULL,connection TEXT NOT NULL,surface TEXT NOT NULL,focus_seq INTEGER NOT NULL,expires INTEGER NOT NULL,step INTEGER NOT NULL,active INTEGER NOT NULL)",
            ):
                db.execute(sql)
            if "run_scope" not in {row["name"] for row in db.execute("PRAGMA table_info(remote_pair)")}:
                db.execute("ALTER TABLE remote_pair ADD COLUMN run_scope TEXT")
            if "last_observed" not in {row["name"] for row in db.execute("PRAGMA table_info(remote_lease)")}:
                db.execute("ALTER TABLE remote_lease ADD COLUMN last_observed INTEGER")
                db.execute("UPDATE remote_lease SET active=0 WHERE active<>0")

    def fence_restored(self, actor):
        """Do not carry live remote authority or route observations into a restored store."""
        self.store._authorize(actor, "checkpoint.restore", "system")
        with self.store.transaction() as db:
            pairs = db.execute("UPDATE remote_pair SET active=0,epoch=epoch+1 WHERE active=1").rowcount
            db.execute("UPDATE remote_connection SET active=0 WHERE active<>0")
            db.execute("UPDATE remote_lease SET active=0 WHERE active<>0")
            db.execute("UPDATE remote_route SET healthy=0 WHERE healthy<>0")
            db.execute("DELETE FROM remote_target")
            db.execute("UPDATE remote_focus SET surface=NULL,seq=seq+1 WHERE surface IS NOT NULL")
            db.execute("UPDATE remote_stop SET state='denied' WHERE state='pending'")
            uncertain = db.execute("UPDATE remote_stop SET state='uncertain',claim=NULL WHERE state IN ('uncertain','kernel_queued')").rowcount
            db.execute("UPDATE remote_stop SET claim=NULL WHERE claim IS NOT NULL")
            return {"remotePairsNeedingAuthorization":pairs,"remoteStopsNeedingReview":uncertain}

    @staticmethod
    def _allow(actor, host, permission):
        Store._authorize(actor, "remote." + permission, "host/" + _id(host))

    @staticmethod
    def _get_host(db, host):
        row = db.execute("SELECT * FROM remote_host WHERE id=?", (host,)).fetchone()
        if row is None:
            raise Rejected("HOST_UNKNOWN")
        return row

    def register_host(self, actor, host, host_identity):
        self._allow(actor, host, "admin")
        identity = _fingerprint(host_identity)
        with self.store.transaction() as db:
            row = db.execute("SELECT id,fingerprint FROM remote_host WHERE id=? OR fingerprint=?",
                             (host, identity)).fetchone()
            if row:
                if (row["id"], row["fingerprint"]) != (host, identity):
                    raise Rejected("HOST_IDENTITY_MISMATCH")
                return
            db.execute("INSERT INTO remote_host VALUES(?,?)", (host, identity))

    def configure_route(self, actor, host, route, *, transport, priority, healthy):
        self._allow(actor, host, "admin")
        if not isinstance(transport, str) or transport not in _TRANSPORTS or type(healthy) is not bool:
            raise Rejected("VALIDATION")
        with self.store.transaction() as db:
            self._get_host(db, host)
            db.execute("INSERT INTO remote_route VALUES(?,?,?,?,?) ON CONFLICT(host,id) DO UPDATE SET "
                       "transport=excluded.transport,priority=excluded.priority,healthy=excluded.healthy",
                       (host, _id(route), transport, _int(priority), int(healthy)))
            if not healthy:
                # The offline receipt can still be inspected or queued, but the
                # dead route cannot be reused to authorize desktop effects.
                db.execute("UPDATE remote_connection SET active=2 WHERE host=? AND route=? AND active=1", (host, route))
                db.execute("UPDATE remote_lease SET active=0 WHERE host=? AND connection IN "
                           "(SELECT id FROM remote_connection WHERE host=? AND route=?)",
                           (host, host, route))

    def pair(self, actor, host, device, rights, *, run=_KEEP_RUN_SCOPE):
        """Bind session authority to a Run; omitted scope keeps an existing scope."""
        self._allow(actor, host, "admin")
        _id(device)
        if run is not _KEEP_RUN_SCOPE and run is not None:
            _id(run)
        if not isinstance(rights, (set, frozenset)) or not rights or not rights <= _RIGHTS:
            raise Rejected("VALIDATION")
        if (("screen.input" in rights and "screen.view" not in rights)
                or ("session.stop" in rights and "session.view" not in rights)):
            raise Rejected("INVALID_GRANTS")
        serialized = canonical(sorted(rights))
        with self.store.transaction() as db:
            self._get_host(db, host)
            existing = db.execute("SELECT * FROM remote_pair WHERE host=? AND device=?", (host, device)).fetchone()
            if run is _KEEP_RUN_SCOPE:
                run = existing["run_scope"] if existing else None
            if run is not None and rights & {"screen.input", "screen.view"}:
                raise Rejected("INVALID_GRANTS")
            if (existing and existing["active"] and existing["rights"] == serialized
                    and existing["run_scope"] == run):
                return existing["epoch"]
            epoch = existing["epoch"] + 1 if existing else 1
            db.execute("INSERT INTO remote_pair(host,device,epoch,rights,active,run_scope) "
                       "VALUES(?,?,?,?,1,?) ON CONFLICT(host,device) DO UPDATE SET "
                       "epoch=excluded.epoch,rights=excluded.rights,active=1,run_scope=excluded.run_scope",
                       (host, device, epoch, serialized, run))
            self._disconnect_device(db, host, device)
            return epoch

    @staticmethod
    def _disconnect_device(db, host, device):
        db.execute("UPDATE remote_connection SET active=0 WHERE host=? AND device=?", (host, device))
        db.execute("UPDATE remote_lease SET active=0 WHERE host=? AND device=?", (host, device))
        db.execute("UPDATE remote_stop SET state='denied' WHERE host=? AND device=? AND state='pending'",
                   (host, device))

    def revoke(self, actor, host, device):
        self._allow(actor, host, "admin")
        with self.store.transaction() as db:
            db.execute("UPDATE remote_pair SET active=0,epoch=epoch+1 WHERE host=? AND device=? AND active=1",
                       (host, _id(device)))
            self._disconnect_device(db, host, device)

    def publish(self, actor, host, target, *, cursor):
        self._allow(actor, host, "publish")
        if type(target) is not Target:
            raise Rejected("VALIDATION")
        binding = target.encoded()
        _int(cursor)
        with self.store.transaction() as db:
            self._get_host(db, host)
            old = db.execute("SELECT * FROM remote_target WHERE host=? AND run=? AND peer=?",
                             (host, target.run, target.peer)).fetchone()
            if old:
                if (target.generation < old["generation"] or cursor < old["cursor"]
                        or (target.generation == old["generation"] and binding != old["binding"])):
                    raise Rejected("STALE_TARGET")
            db.execute("INSERT INTO remote_target VALUES(?,?,?,?,?,?) ON CONFLICT(host,run,peer) DO UPDATE SET "
                       "binding=excluded.binding,generation=excluded.generation,cursor=excluded.cursor",
                       (host, target.run, target.peer, binding, target.generation, cursor))

    def _device(self, db, actor, host, permission):
        self._allow(actor, host, "connect")
        row = db.execute("SELECT * FROM remote_pair WHERE host=? AND device=?", (host, _id(actor.subject))).fetchone()
        if not row or not row["active"] or permission not in json.loads(row["rights"]):
            raise Rejected("SCOPE_DENIED")
        return row

    @staticmethod
    def _within_run(pair, run):
        return pair["run_scope"] is None or pair["run_scope"] == run

    def routes(self, actor, host):
        with self.store.read_snapshot() as db:
            self._device(db, actor, host, "session.view")
            rows = db.execute("SELECT id,transport,priority,healthy FROM remote_route WHERE host=? ORDER BY priority,id", (host,))
            return [dict(r) for r in rows]

    def attach(self, actor, host, route, target, *, authenticated_host, cursor):
        if type(target) is not Target:
            raise Rejected("VALIDATION")
        binding = target.encoded()
        _int(cursor)
        with self.store.transaction() as db:
            pair = self._device(db, actor, host, "session.view")
            if not self._within_run(pair, target.run):
                raise Rejected("SCOPE_DENIED")
            if self._get_host(db, host)["fingerprint"] != _fingerprint(authenticated_host):
                raise Rejected("HOST_IDENTITY_MISMATCH")
            route_row = db.execute("SELECT healthy FROM remote_route WHERE host=? AND id=?",
                                   (host, _id(route))).fetchone()
            if not route_row or not route_row["healthy"]:
                raise Rejected("ROUTE_OFFLINE")
            current = db.execute("SELECT * FROM remote_target WHERE host=? AND run=? AND peer=?",
                                 (host, target.run, target.peer)).fetchone()
            if not current or current["binding"] != binding:
                raise Rejected("STALE_TARGET")
            if cursor > current["cursor"]:
                raise Rejected("INVALID_CURSOR")
            db.execute("UPDATE remote_connection SET active=0 WHERE host=? AND device=? AND run=? AND peer=?",
                       (host, actor.subject, target.run, target.peer))
            db.execute("UPDATE remote_lease SET active=0 WHERE host=? AND device=? AND connection IN "
                       "(SELECT id FROM remote_connection WHERE active=0)", (host, actor.subject))
            key = uuid4().hex
            db.execute("INSERT INTO remote_connection VALUES(?,?,?,?,?,?,?,?,1)",
                       (key, host, actor.subject, pair["epoch"], route, target.run, target.peer, binding))
            return {"connection": key, "host": host, "route": route, "target": asdict(target),
                    "resumeAfter": cursor, "latest": current["cursor"]}

    def _connection(self, db, actor, host, key, permission, *, live=False):
        pair = self._device(db, actor, host, permission)
        row = db.execute("SELECT * FROM remote_connection WHERE id=? AND host=? AND device=? AND epoch=?",
                         (_id(key), host, actor.subject, pair["epoch"])).fetchone()
        if not row or not row["active"]:
            raise Rejected("CONNECTION_STALE")
        if not self._within_run(pair, row["run"]):
            raise Rejected("SCOPE_DENIED")
        if live:
            if row["active"] != 1:
                raise Rejected("ROUTE_OFFLINE")
            route = db.execute("SELECT healthy FROM remote_route WHERE host=? AND id=?",
                               (host, row["route"])).fetchone()
            if not route or not route["healthy"]:
                raise Rejected("ROUTE_OFFLINE")
        return row

    @staticmethod
    def _current(db, conn):
        row = db.execute("SELECT binding FROM remote_target WHERE host=? AND run=? AND peer=?",
                         (conn["host"], conn["run"], conn["peer"])).fetchone()
        return row is not None and row["binding"] == conn["binding"]

    def session_status(self, actor, host, connection, *, seen_cursor):
        """Return only stored observation metadata, not a liveness or Stop receipt."""
        _int(seen_cursor)
        with self.store.read_snapshot() as db:
            conn = self._connection(db,actor,host,connection,"session.view")
            row = db.execute("SELECT binding,cursor FROM remote_target WHERE host=? AND run=? AND peer=?",
                             (host,conn["run"],conn["peer"])).fetchone()
            if row is None or row["binding"] != conn["binding"]:
                raise Rejected("STALE_TARGET")
            route = db.execute("SELECT healthy FROM remote_route WHERE host=? AND id=?",
                               (host,conn["route"])).fetchone()
            available = conn["active"] == 1 and route is not None and route["healthy"] == 1
            if available and seen_cursor > row["cursor"]:
                raise Rejected("INVALID_CURSOR")
            return {"run":conn["run"],"peer":conn["peer"],"route":conn["route"],
                    "routeState":"recorded_available" if available else "reattach_required",
                    "seenCursor":seen_cursor,"latestCursor":row["cursor"] if available else None}

    def disconnect(self, actor, host, connection):
        with self.store.transaction() as db:
            row = self._connection(db, actor, host, connection, "session.view")
            db.execute("UPDATE remote_connection SET active=0 WHERE id=?", (row["id"],))
            db.execute("UPDATE remote_lease SET active=0 WHERE connection=?", (row["id"],))

    def _stop_state(self, db, row):
        if row["state"] != "kernel_queued":
            return row["state"]
        effect = db.execute("""SELECT e.state,e.stream,k.store_instance FROM remote_kernel_stop k
            JOIN effects e ON e.id=k.effect WHERE k.host=? AND k.id=?""",
            (row["host"],row["id"])).fetchone()
        if (effect and effect["store_instance"] == self.store.instance(db)
                and effect["stream"] == "run/" + row["run"] and effect["state"] in ("pending","claimed")):
            return "kernel_queued"
        return "uncertain"

    def request_stop(self, actor, host, connection, operation_id):
        operation_id = _id(operation_id)
        with self.store.transaction() as db:
            conn = self._connection(db, actor, host, connection, "session.stop")
            existing = db.execute("SELECT * FROM remote_stop WHERE host=? AND id=?", (host, operation_id)).fetchone()
            if existing:
                if (existing["device"], existing["epoch"]) != (actor.subject, conn["epoch"]):
                    raise Rejected("SCOPE_DENIED")
                if existing["binding"] != conn["binding"]:
                    raise Rejected("IDEMPOTENCY_CONFLICT")
                return {"operationId": operation_id, "state": self._stop_state(db,existing)}
            if not self._current(db, conn):
                raise Rejected("STALE_TARGET")
            db.execute("INSERT INTO remote_stop VALUES(?,?,?,?,?,?,?,'pending',NULL)",
                       (host, operation_id, actor.subject, conn["epoch"], conn["run"], conn["peer"], conn["binding"]))
            return {"operationId": operation_id, "state": "pending"}

    def stop_status(self, actor, host, operation_id):
        with self.store.read_snapshot() as db:
            pair = self._device(db, actor, host, "session.stop")
            row = db.execute("SELECT * FROM remote_stop WHERE host=? AND id=? AND device=? AND epoch=?",
                             (host, _id(operation_id), actor.subject, pair["epoch"])).fetchone()
            if row is None or not self._within_run(pair, row["run"]):
                raise Rejected("NOT_FOUND")
            return {"operationId": operation_id, "state": self._stop_state(db,row)}

    def enqueue_kernel_stop(self, host_actor, lead, host, operation_id, native):
        """Atomically hand off a paired-device request to the exact Kernel StopPeer.

        The trusted host picks a registry target and a separately authorized
        Lead/owner principal, not a role or Task copied from the remote client.
        Merely creating the effect is never native acknowledgment.
        """
        from .kernel import Kernel
        from .native_registry import NativeRegistry, NativeTarget

        self._allow(host_actor,host,"dispatch")
        operation_id = _id(operation_id)
        if type(native) is not NativeTarget or native.host != host:
            raise Rejected("STALE_TARGET")
        stream = "run/" + native.run
        self.store._authorize(host_actor,"native.resolve",stream)
        self.store._authorize(host_actor,"native.host","host/"+host)
        self.store._authorize(lead,"StopPeer",stream)
        registry = NativeRegistry(self.store)
        with self.store.transaction() as db:
            row = db.execute("SELECT * FROM remote_stop WHERE host=? AND id=?",(host,operation_id)).fetchone()
            if row is None or (row["run"],row["peer"]) != (native.run,native.peer):
                raise Rejected("STALE_TARGET")
            pair = db.execute("SELECT * FROM remote_pair WHERE host=? AND device=?",(host,row["device"])).fetchone()
            if (not pair or not pair["active"] or pair["epoch"] != row["epoch"]
                    or "session.stop" not in json.loads(pair["rights"]) or not self._within_run(pair,row["run"])):
                raise Rejected("SCOPE_DENIED")
            visible = Target(**json.loads(row["binding"]))
            if target_for_native(native,generation=visible.generation) != visible or not self._current(db,row):
                raise Rejected("STALE_TARGET")
            agg = db.execute("SELECT version,state FROM aggregates WHERE stream=?",(stream,)).fetchone()
            if not agg:
                raise Rejected("STALE_TARGET")
            state = json.loads(agg["state"])
            if lead.subject not in {state["createdBy"],state["lead"]}:
                raise Rejected("SCOPE_DENIED")
            instance = self.store.instance(db)
            if row["state"] in ("kernel_queued","acknowledged"):
                existing = db.execute("SELECT store_instance FROM remote_kernel_stop WHERE host=? AND id=?",
                                      (host,operation_id)).fetchone()
                if existing and existing["store_instance"] == instance:
                    return {"operationId":operation_id,"state":self._stop_state(db,row)}
                raise Rejected("STORE_INSTANCE_CHANGED")
            if row["state"] != "pending" or registry.target(host_actor,native.run,native.task,connection=db) != native:
                raise Rejected("STALE_TARGET")
            key = "remote-stop-" + sha256(canonical([instance,host,operation_id]).encode("utf-8")).hexdigest()
            receipt = Kernel(self.store).command(lead,native.run,"StopPeer",
                       {"version":agg["version"],"generation":native.run_epoch,"key":key,
                        "payload":{"taskId":native.task,"peer":native.peer,"attempt":native.attempt}},
                       connection=db,_native_remote_stop=True)
            db.execute("INSERT INTO remote_kernel_stop VALUES (?,?,?,?)",(host,operation_id,instance,receipt["effectId"]))
            db.execute("UPDATE remote_stop SET state='kernel_queued' WHERE host=? AND id=?",(host,operation_id))
            return {"operationId":operation_id,"state":"kernel_queued"}

    def claim_stop(self, actor, host, operation_id):
        """Record an uncertain local dispatch claim; never resubmit on crash."""
        self._allow(actor, host, "dispatch")
        with self.store.transaction() as db:
            row = db.execute("SELECT * FROM remote_stop WHERE host=? AND id=?", (host, _id(operation_id))).fetchone()
            if not row or row["state"] != "pending":
                return None
            if json.loads(row["binding"])["launch"].startswith(_NATIVE_TARGET_PREFIX):
                raise Rejected("KERNEL_STOP_REQUIRED")
            pair = db.execute("SELECT * FROM remote_pair WHERE host=? AND device=?", (host, row["device"])).fetchone()
            if (not pair or not pair["active"] or pair["epoch"] != row["epoch"]
                    or "session.stop" not in json.loads(pair["rights"]) or not self._within_run(pair, row["run"])):
                db.execute("UPDATE remote_stop SET state='denied' WHERE host=? AND id=?", (host, operation_id))
                return None
            if not self._current(db, row):
                db.execute("UPDATE remote_stop SET state='stale' WHERE host=? AND id=?", (host, operation_id))
                return None
            key = uuid4().hex
            db.execute("UPDATE remote_stop SET state='uncertain',claim=? WHERE host=? AND id=?",
                       (key, host, operation_id))
            return {"operationId": operation_id, "claim": key, "target": json.loads(row["binding"])}

    def complete_stop(self, actor, host, operation_id, claim, observed_target, *, confirmed):
        """Accept only matching readback supplied by the local host adapter."""
        self._allow(actor, host, "dispatch")
        if type(observed_target) is not Target or type(confirmed) is not bool:
            raise Rejected("VALIDATION")
        binding = observed_target.encoded()
        with self.store.transaction() as db:
            row = db.execute("SELECT binding,state FROM remote_stop WHERE host=? AND id=? AND claim=?",
                             (host, _id(operation_id), _id(claim))).fetchone()
            if not row or row["binding"] != binding:
                raise Rejected("RECEIPT_MISMATCH")
            if confirmed:
                db.execute("UPDATE remote_stop SET state='acknowledged' WHERE host=? AND id=?", (host, operation_id))
                return "acknowledged"
            return row["state"]

    def observe_focus(self, actor, host, surface):
        self._allow(actor, host, "input-admin")
        if surface is not None:
            _id(surface)
        with self.store.transaction() as db:
            self._get_host(db, host)
            row = db.execute("SELECT * FROM remote_focus WHERE host=?", (host,)).fetchone()
            if row and row["surface"] == surface:
                return row["seq"]
            seq = 1 if not row else row["seq"] + 1
            db.execute("INSERT INTO remote_focus VALUES(?,?,?) ON CONFLICT(host) DO UPDATE SET "
                       "surface=excluded.surface,seq=excluded.seq", (host, surface, seq))
            db.execute("UPDATE remote_lease SET active=0 WHERE host=?", (host,))
            return seq

    def view_screen(self, actor, host, connection):
        """Check screen-view permission; return metadata only."""
        with self.store.read_snapshot() as db:
            conn = self._connection(db, actor, host, connection, "screen.view", live=True)
            if not self._current(db, conn):
                raise Rejected("STALE_TARGET")
            focus = db.execute("SELECT surface,seq FROM remote_focus WHERE host=?", (host,)).fetchone()
            return dict(focus) if focus else {"surface": None, "seq": 0}

    def grant_input(self, owner, controller, host, connection, *, surface, now, ttl_ms):
        self._allow(owner, host, "input-admin")
        _id(surface)
        expires = _int(_int(now) + _int(ttl_ms, minimum=1))
        if ttl_ms > 60_000:
            raise Rejected("VALIDATION")
        with self.store.transaction() as db:
            conn = self._connection(db, controller, host, connection, "screen.input", live=True)
            if not self._current(db, conn):
                raise Rejected("STALE_TARGET")
            row = db.execute("SELECT * FROM remote_focus WHERE host=? AND surface=?", (host, surface)).fetchone()
            if not row:
                raise Rejected("FOCUS_MISMATCH")
            key = uuid4().hex
            db.execute("INSERT INTO remote_lease(host,id,device,connection,surface,focus_seq,expires,step,active,last_observed) "
                       "VALUES(?,?,?,?,?,?,?,0,1,?) ON CONFLICT(host) DO UPDATE SET "
                       "id=excluded.id,device=excluded.device,connection=excluded.connection,surface=excluded.surface,"
                       "focus_seq=excluded.focus_seq,expires=excluded.expires,step=0,active=1,last_observed=excluded.last_observed",
                       (host, key, controller.subject, conn["id"], surface, row["seq"], expires, now))
            return key

    def take_over(self, owner, host):
        self._allow(owner, host, "input-admin")
        with self.store.transaction() as db:
            db.execute("UPDATE remote_lease SET active=0 WHERE host=?", (host,))

    def input_permit(self, actor, host, connection, lease, *, surface, step, now):
        """Reserve one step; no keyboard/mouse sequence is persisted or replayed.

        The eventual desktop adapter must fence execution with its local
        focus/takeover loop; this return value is not evidence of real input.
        """
        _id(surface)
        _int(step, minimum=1)
        _int(now)
        with self.store.transaction() as db:
            conn = self._connection(db, actor, host, connection, "screen.input", live=True)
            if not self._current(db, conn):
                raise Rejected("STALE_TARGET")
            row = db.execute("SELECT * FROM remote_lease WHERE host=? AND id=? AND device=? AND connection=?",
                             (host, _id(lease), actor.subject, connection)).fetchone()
            if not row or not row["active"]:
                raise Rejected("LEASE_INACTIVE")
            if row["last_observed"] is None or not row["last_observed"] <= now < row["expires"]:
                # Commit this fence before reporting denial. An expired lease,
                # an unknown legacy clock, or a reversed clock must not resume.
                db.execute("UPDATE remote_lease SET active=0 WHERE host=?", (host,))
            else:
                focus = db.execute("SELECT * FROM remote_focus WHERE host=?", (host,)).fetchone()
                if not focus or (focus["surface"], focus["seq"]) != (surface, row["focus_seq"]) or row["surface"] != surface:
                    raise Rejected("FOCUS_MISMATCH")
                if step != row["step"] + 1:
                    raise Rejected("STEP_OUT_OF_ORDER")
                db.execute("UPDATE remote_lease SET step=?,last_observed=? WHERE host=?", (step, now, host))
                return {"lease": lease, "step": step, "focusSeq": row["focus_seq"], "state": "permitted_not_executed"}
        raise Rejected("LEASE_INACTIVE")
