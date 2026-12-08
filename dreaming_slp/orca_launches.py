"""Registry for local Orca Lead panes verified by the owning host.

The caller must obtain IDs from a trusted launch receipt, not from panel
parameters, titles, or a provider thread ID. No panel route creates records.
"""
from dataclasses import asdict, dataclass
import json
import re

from .store import Rejected, canonical

_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}\Z")


def _check_id(value):
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise Rejected("ORCA_LAUNCH_INVALID")
    return value


@dataclass(frozen=True)
class OrcaLeadLaunch:
    run: str
    generation: int
    lead: str
    launch_id: str
    runtime_id: str
    workspace_id: str
    terminal_id: str
    session_id: str

    def __post_init__(self):
        for value in (self.run,self.lead,self.launch_id,self.runtime_id,
                      self.workspace_id,self.terminal_id,self.session_id):
            _check_id(value)
        if type(self.generation) is not int or not 1 <= self.generation <= 2**31-1:
            raise Rejected("ORCA_LAUNCH_INVALID")

    def focus_binding(self):
        return {"run":self.run,"generation":self.generation,"lead":self.lead,
                "launchId":self.launch_id,"hostId":"local","runtimeId":self.runtime_id,
                "workspaceId":self.workspace_id,"terminalId":self.terminal_id,"sessionId":self.session_id}


@dataclass(frozen=True)
class OrcaLaunchIntent:
    """Trusted planned launch identity. Contains no prompt, command or account."""
    run: str
    generation: int
    lead: str
    launch_id: str
    runtime_id: str
    project_id: str
    workspace_id: str
    agent: str

    def __post_init__(self):
        for name, value in vars(self).items():
            if name != "generation":
                _check_id(value)
        if type(self.generation) is not int or not 1 <= self.generation <= 2**31-1:
            raise Rejected("ORCA_LAUNCH_INVALID")

    def acknowledged(self, terminal_id):
        return {"run":self.run,"generation":self.generation,"lead":self.lead,
                "launchId":self.launch_id,"runtimeId":self.runtime_id,"projectId":self.project_id,
                "workspaceId":self.workspace_id,"terminalId":terminal_id,"hostId":"local","agent":self.agent}


class OrcaLaunchRegistry:
    def __init__(self, store, *, initialize=True):
        self.store = store
        if not initialize:
            return
        with store.transaction() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS orca_lead_launches (
                launch_id TEXT PRIMARY KEY, run TEXT NOT NULL, generation INTEGER NOT NULL,
                lead TEXT NOT NULL, runtime_id TEXT NOT NULL, workspace_id TEXT NOT NULL,
                terminal_id TEXT NOT NULL, session_id TEXT NOT NULL, instance TEXT NOT NULL,
                active INTEGER NOT NULL CHECK(active IN (0,1)),
                UNIQUE(runtime_id,terminal_id), UNIQUE(runtime_id,session_id)
            )""")
            db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS orca_lead_active
                ON orca_lead_launches(run,instance) WHERE active=1""")
            db.execute("""CREATE TABLE IF NOT EXISTS orca_lead_launch_intents (
                launch_id TEXT PRIMARY KEY, run TEXT NOT NULL, instance TEXT NOT NULL, runtime_id TEXT NOT NULL,
                payload TEXT NOT NULL, terminal_id TEXT, released INTEGER NOT NULL CHECK(released IN (0,1))
            )""")
            db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS orca_lead_open_intent
                ON orca_lead_launch_intents(run,instance) WHERE released=0""")
            db.execute("""CREATE INDEX IF NOT EXISTS orca_lead_terminal_claim
                ON orca_lead_launch_intents(runtime_id,terminal_id)""")


    @staticmethod
    def _current(db, run):
        row = db.execute("SELECT generation,state FROM aggregates WHERE stream=?", ("run/"+run,)).fetchone()
        if row is None:
            raise Rejected("NOT_FOUND")
        return row["generation"], json.loads(row["state"])

    @staticmethod
    def _record(row):
        return OrcaLeadLaunch(*(row[key] for key in (
            "run","generation","lead","launch_id","runtime_id","workspace_id","terminal_id","session_id"
        )))

    def _require_current(self, db, target):
        generation, state = self._current(db,target.run)
        if (generation != target.generation or state.get("lead") != target.lead or
                state.get("stopped") or state.get("completed")):
            raise Rejected("ORCA_LEAD_CHANGED")

    def _authorize_record(self, actor, run):
        self.store._authorize(actor,"orca.launch.record","run/"+run)
        self.store._authorize(actor,"orca.launch.record","host/local")

    def begin(self, actor, intent):
        """Return a one-use send decision. An unknown send is never replayed."""
        if not isinstance(intent,OrcaLaunchIntent):
            raise Rejected("ORCA_LAUNCH_INVALID")
        self._authorize_record(actor,intent.run)
        encoded = canonical(asdict(intent))
        with self.store.transaction() as db:
            self._require_current(db,intent)
            instance = self.store.instance(db)
            saved = db.execute("SELECT * FROM orca_lead_launch_intents WHERE launch_id=?",
                               (intent.launch_id,)).fetchone()
            if saved:
                if saved["payload"] != encoded or saved["instance"] != instance or saved["released"]:
                    raise Rejected("ORCA_LAUNCH_CHANGED")
                return "ACKNOWLEDGED" if saved["terminal_id"] else "SEND_UNCERTAIN"
            if db.execute("""SELECT 1 FROM orca_lead_launch_intents WHERE run=? AND released=0
                             AND (instance=? OR runtime_id=?)""",(intent.run,instance,intent.runtime_id)).fetchone():
                raise Rejected("ORCA_LAUNCH_ALREADY_CLAIMED")
            if db.execute("""SELECT 1 FROM orca_lead_launches WHERE run=? AND active=1
                             AND (instance=? OR runtime_id=?)""",(intent.run,instance,intent.runtime_id)).fetchone():
                raise Rejected("ORCA_LAUNCH_ALREADY_ACTIVE")
            db.execute("INSERT INTO orca_lead_launch_intents VALUES(?,?,?,?,?,NULL,0)",
                       (intent.launch_id,intent.run,instance,intent.runtime_id,encoded))
            return "SEND_ONCE"

    @staticmethod
    def _require_terminal_claim(db, runtime_id, terminal_id, launch_id):
        # ACK is already a durable claim, even before session registration.
        # Retired records keep their IDs fenced for the same host runtime.
        for table in ("orca_lead_launch_intents", "orca_lead_launches"):
            if db.execute(
                f"""SELECT 1 FROM {table} WHERE runtime_id=? AND terminal_id=? AND launch_id!=?""",
                (runtime_id,terminal_id,launch_id),
            ).fetchone():
                raise Rejected("ORCA_PANE_ALREADY_BOUND")

    def acknowledge(self, actor, intent, terminal_id):
        if not isinstance(intent,OrcaLaunchIntent):
            raise Rejected("ORCA_LAUNCH_INVALID")
        _check_id(terminal_id)
        self._authorize_record(actor,intent.run)
        with self.store.transaction() as db:
            saved = db.execute("SELECT * FROM orca_lead_launch_intents WHERE launch_id=?",
                               (intent.launch_id,)).fetchone()
            if (not saved or saved["payload"] != canonical(asdict(intent)) or saved["released"] or
                    saved["instance"] != self.store.instance(db) or saved["terminal_id"] not in (None,terminal_id)):
                raise Rejected("ORCA_LAUNCH_CHANGED")
            self._require_terminal_claim(db,intent.runtime_id,terminal_id,intent.launch_id)
            # Preserve a genuinely late ACK for review, but require a current
            # Run again before anybody can resolve it or activate a pane.
            db.execute("UPDATE orca_lead_launch_intents SET terminal_id=? WHERE launch_id=?",
                       (terminal_id,intent.launch_id))

    def launch_ack(self, actor, intent):
        if not isinstance(intent,OrcaLaunchIntent):
            raise Rejected("ORCA_LAUNCH_INVALID")
        self._authorize_record(actor,intent.run)
        with self.store.transaction() as db:
            self._require_current(db,intent)
            saved = db.execute("SELECT * FROM orca_lead_launch_intents WHERE launch_id=?",
                               (intent.launch_id,)).fetchone()
            if (not saved or saved["payload"] != canonical(asdict(intent)) or saved["released"] or
                    saved["instance"] != self.store.instance(db) or not saved["terminal_id"]):
                return None
            return intent.acknowledged(saved["terminal_id"])

    def register(self, actor, launch, *, require_ack=False):
        if not isinstance(launch, OrcaLeadLaunch):
            raise Rejected("ORCA_LAUNCH_INVALID")
        self._authorize_record(actor,launch.run)
        with self.store.transaction() as db:
            instance = self.store.instance(db)
            self._require_current(db,launch)
            self._require_terminal_claim(db,launch.runtime_id,launch.terminal_id,launch.launch_id)
            planned = db.execute("""SELECT * FROM orca_lead_launch_intents WHERE launch_id=? OR
                                    (run=? AND (instance=? OR runtime_id=?) AND released=0)""",
                                 (launch.launch_id,launch.run,instance,launch.runtime_id)).fetchall()
            if require_ack and not planned:
                raise Rejected("ORCA_LAUNCH_ACK_MISMATCH")
            if planned:
                expected = {key:getattr(launch,key) for key in (
                    "run","generation","lead","launch_id","runtime_id","workspace_id")}
                receipt = planned[0]
                intent_body = json.loads(receipt["payload"])
                if (len(planned)!=1 or receipt["released"] or receipt["instance"]!=instance or
                        receipt["terminal_id"]!=launch.terminal_id or
                        any(intent_body.get(key)!=value for key,value in expected.items())):
                    raise Rejected("ORCA_LAUNCH_ACK_MISMATCH")
            same = db.execute("SELECT * FROM orca_lead_launches WHERE launch_id=?", (launch.launch_id,)).fetchone()
            if same and same["active"] and same["instance"] == instance and self._record(same) == launch:
                return
            if same or db.execute("""SELECT 1 FROM orca_lead_launches WHERE runtime_id=?
                                      AND (terminal_id=? OR session_id=?)""",
                                  (launch.runtime_id,launch.terminal_id,launch.session_id)).fetchone():
                raise Rejected("ORCA_PANE_ALREADY_BOUND")
            if db.execute("SELECT 1 FROM orca_lead_launches WHERE run=? AND instance=? AND active=1",
                          (launch.run,instance)).fetchone():
                raise Rejected("ORCA_LAUNCH_ALREADY_ACTIVE")
            db.execute("INSERT INTO orca_lead_launches VALUES(?,?,?,?,?,?,?,?,?,1)",
                       (launch.launch_id,launch.run,launch.generation,launch.lead,launch.runtime_id,
                        launch.workspace_id,launch.terminal_id,launch.session_id,instance))

    def retire(self, actor, launch):
        """Trusted host only: retire after independent closure readback."""
        if not isinstance(launch, OrcaLeadLaunch):
            raise Rejected("ORCA_LAUNCH_INVALID")
        self._authorize_record(actor,launch.run)
        with self.store.transaction() as db:
            row = db.execute("SELECT * FROM orca_lead_launches WHERE launch_id=?", (launch.launch_id,)).fetchone()
            if not row or row["instance"] != self.store.instance(db) or self._record(row) != launch:
                raise Rejected("ORCA_LAUNCH_CHANGED")
            db.execute("UPDATE orca_lead_launches SET active=0 WHERE launch_id=?", (launch.launch_id,))
            db.execute("UPDATE orca_lead_launch_intents SET released=1 WHERE launch_id=? AND instance=?",
                       (launch.launch_id,self.store.instance(db)))

    def check_owner_plan(self, actor, intent):
        if not isinstance(intent, OrcaLaunchIntent):
            raise Rejected("ORCA_LAUNCH_INVALID")
        self.store._authorize(actor,"orca.launch.focus","run/"+intent.run)
        with self.store.read_snapshot() as db:
            _, state = self._current(db,intent.run)
            if actor.subject != state.get("createdBy"):
                raise Rejected("SCOPE_DENIED")
            self._require_current(db,intent)
            return True

    def resolve(self, actor, run, runtime_id, *, require_ack=False):
        run, runtime_id = _check_id(run), _check_id(runtime_id)
        self.store._authorize(actor,"orca.launch.focus","run/"+run)
        with self.store.read_snapshot() as db:
            generation, state = self._current(db,run)
            if actor.subject != state.get("createdBy"):
                raise Rejected("SCOPE_DENIED")
            if (state.get("stopped") or state.get("completed") or
                    not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='orca_lead_launches'").fetchone()):
                return None
            row = db.execute("""SELECT * FROM orca_lead_launches WHERE run=? AND generation=? AND lead=?
                                AND runtime_id=? AND instance=? AND active=1""",
                             (run,generation,state.get("lead"),runtime_id,self.store.instance(db))).fetchone()
            if row is None:
                return None
            record = self._record(row)
            if not require_ack:
                return record
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='orca_lead_launch_intents'").fetchone():
                return None
            ack = db.execute("""SELECT payload FROM orca_lead_launch_intents WHERE launch_id=?
                                AND instance=? AND runtime_id=? AND terminal_id=? AND released=0""",
                             (record.launch_id,self.store.instance(db),runtime_id,record.terminal_id)).fetchone()
            if not ack:
                return None
            plan = OrcaLaunchIntent(**json.loads(ack["payload"]))
            if (plan.run,plan.generation,plan.lead,plan.workspace_id) != (
                    record.run,record.generation,record.lead,record.workspace_id):
                return None
            return {**record.focus_binding(),"projectId":plan.project_id}
