"""Durable handoff to adapters. An orphaned claim is never blindly replayed."""
from dataclasses import dataclass
import json
from uuid import uuid4

from .store import Rejected


@dataclass(frozen=True)
class Claim:
    effect_id: str
    stream: str
    generation: int
    token: str
    payload: dict


def proven_unsent_launch(db, stream, task_id, task, generation, *, allow_pending=False):
    """Use only inside the same transaction as the relevant dispatch fence."""
    if task.get("binding") is not None or task.get("stateBeforeStop",task.get("status"))!="ASSIGNED":
        return False
    rows=db.execute(
        "SELECT state,claim FROM effects WHERE stream=? AND generation=?"
        " AND json_extract(body,'$.kind')='launch' AND json_extract(body,'$.taskId')=?"
        " AND json_extract(body,'$.attempt')=? AND json_extract(body,'$.peer')=?"
        " AND json_extract(body,'$.worktree')=? LIMIT 2",
        (stream,generation,task_id,task["attempt"],task["peer"],task["worktree"])).fetchall()
    return len(rows)==1 and rows[0]["claim"] is None and (
        rows[0]["state"]=="fenced" or (allow_pending and rows[0]["state"]=="pending"))


class Effects:
    def __init__(self, store):
        self.store = store

    def quarantine_restored(self, actor):
        """Keep unresolved copied effects non-dispatchable pending reconciliation."""
        self.store._authorize(actor, "checkpoint.restore", "system")
        with self.store.transaction() as db:
            # Pending is relative to the snapshot. It is not proof of non-send:
            # the original dispatcher may have handed off the same ID later.
            db.execute("""UPDATE effects SET state='uncertain',claim=NULL
                          WHERE state IN ('pending','claimed','uncertain')""")
            return db.execute("SELECT count(*) FROM effects WHERE state='uncertain'").fetchone()[0]

    def claim(self, actor, stream, *, kinds=None, eligible=None, after_scan=None):
        """Claim the oldest eligible current-generation effect under the write lock."""
        self.store._authorize(actor, "dispatch", stream)
        params = [stream]
        where = "WHERE e.stream=? AND e.state='pending'"
        if kinds is not None:
            if not isinstance(kinds,(tuple,list)) or not kinds or len(kinds)>16 or not all(
                isinstance(k,str) and 0<len(k)<=80 for k in kinds
            ):
                raise Rejected("VALIDATION")
            marks = ",".join("?" for _ in kinds)
            where += f" AND json_extract(e.body,'$.kind') IN ({marks})"
            params.extend(kinds)
        with self.store.transaction() as db:
            query = ("SELECT e.* FROM effects e JOIN aggregates a ON a.stream=e.stream AND a.generation=e.generation "
                     + where + " ORDER BY e.rowid")
            if eligible is None:
                query += " LIMIT 1"
            with_payload = db.execute(query, params)
            selected = None
            scanned = [] if after_scan is not None else None
            try:
                for row in with_payload:
                    payload = json.loads(row["body"])
                    if scanned is not None:
                        scanned.append(row["id"])
                    # The in-process eligibility check only reads domain state.
                    # It must not perform external I/O or mutate this cursor's rows.
                    if eligible is None or eligible(db, payload):
                        selected = row
                        break
            finally:
                with_payload.close()
            if after_scan is not None:
                after_scan(db,scanned)
            if selected is None:
                return None
            token = str(uuid4())
            db.execute("UPDATE effects SET state='claimed',claim=? WHERE id=?", (token, selected["id"]))
            return Claim(selected["id"], stream, selected["generation"], token, payload)

    def confirm(self, actor, claim, outcome, *, expected_instance=None):
        """Call only after authenticated adapter readback. An ACK alone is not verification."""
        self.store._authorize(actor, "dispatch", claim.stream)
        if outcome not in {"applied", "not_applied", "uncertain"}:
            raise Rejected("VALIDATION")
        with self.store.transaction() as db:
            if expected_instance is not None and self.store.instance(db) != expected_instance:
                raise Rejected("STORE_INSTANCE_CHANGED")
            row = db.execute("SELECT state FROM effects WHERE id=? AND stream=? AND generation=? AND claim=?",
                             (claim.effect_id, claim.stream, claim.generation, claim.token)).fetchone()
            if row is None:
                raise Rejected("STALE_CLAIM")
            if row["state"] == outcome:
                return outcome
            if row["state"] != "claimed":
                raise Rejected("NEEDS_RECONCILIATION")
            db.execute("UPDATE effects SET state=? WHERE id=?", (outcome, claim.effect_id))
            return outcome

    def quarantine_orphan(self, actor, claim):
        """Use after confirming the old worker is gone, never on timeout alone."""
        self.store._authorize(actor, "recover", claim.stream)
        with self.store.transaction() as db:
            db.execute("UPDATE effects SET state='uncertain' WHERE id=? AND stream=? AND generation=? AND claim=? AND state='claimed'",
                       (claim.effect_id, claim.stream, claim.generation, claim.token))
            row = db.execute("SELECT state FROM effects WHERE id=? AND stream=? AND generation=? AND claim=?",
                             (claim.effect_id, claim.stream, claim.generation, claim.token)).fetchone()
            if row is None:
                raise Rejected("STALE_CLAIM")
            return row["state"]
