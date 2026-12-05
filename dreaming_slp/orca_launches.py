"""Registry for local Orca Lead panes verified by the owning host.

The caller must obtain IDs from a trusted launch receipt, not from panel
parameters, titles, or a provider thread ID. No panel route creates records.
"""
from dataclasses import dataclass
import json
import re

from .store import Rejected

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


class OrcaLaunchRegistry:
    def __init__(self, store):
        self.store = store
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

    def register(self, actor, launch):
        if not isinstance(launch, OrcaLeadLaunch):
            raise Rejected("ORCA_LAUNCH_INVALID")
        self.store._authorize(actor,"orca.launch.record","run/"+launch.run)
        self.store._authorize(actor,"orca.launch.record","host/local")
        with self.store.transaction() as db:
            instance = self.store.instance(db)
            generation, state = self._current(db,launch.run)
            if (generation != launch.generation or state.get("lead") != launch.lead or
                    state.get("stopped") or state.get("completed")):
                raise Rejected("ORCA_LEAD_CHANGED")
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
        if not isinstance(launch, OrcaLeadLaunch):
            raise Rejected("ORCA_LAUNCH_INVALID")
        self.store._authorize(actor,"orca.launch.record","run/"+launch.run)
        self.store._authorize(actor,"orca.launch.record","host/local")
        with self.store.transaction() as db:
            row = db.execute("SELECT * FROM orca_lead_launches WHERE launch_id=?", (launch.launch_id,)).fetchone()
            if not row or row["instance"] != self.store.instance(db) or self._record(row) != launch:
                raise Rejected("ORCA_LAUNCH_CHANGED")
            db.execute("UPDATE orca_lead_launches SET active=0 WHERE launch_id=?", (launch.launch_id,))

    def resolve(self, actor, run, runtime_id):
        run, runtime_id = _check_id(run), _check_id(runtime_id)
        self.store._authorize(actor,"orca.launch.focus","run/"+run)
        with self.store.transaction() as db:
            generation, state = self._current(db,run)
            if actor.subject != state.get("createdBy"):
                raise Rejected("SCOPE_DENIED")
            if state.get("stopped") or state.get("completed"):
                return None
            row = db.execute("""SELECT * FROM orca_lead_launches WHERE run=? AND generation=? AND lead=?
                                AND runtime_id=? AND instance=? AND active=1""",
                             (run,generation,state.get("lead"),runtime_id,self.store.instance(db))).fetchone()
            return self._record(row) if row else None
