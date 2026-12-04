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


class Effects:
    def __init__(self, store):
        self.store = store

    def claim(self, actor, stream):
        self.store._authorize(actor, "dispatch", stream)
        with self.store.transaction() as db:
            row = db.execute(
                "SELECT e.* FROM effects e JOIN aggregates a ON a.stream=e.stream AND a.generation=e.generation "
                "WHERE e.stream=? AND e.state='pending' ORDER BY e.rowid LIMIT 1", (stream,)).fetchone()
            if row is None:
                return None
            token = str(uuid4())
            db.execute("UPDATE effects SET state='claimed',claim=? WHERE id=?", (token, row["id"]))
            return Claim(row["id"], stream, row["generation"], token, json.loads(row["body"]))

    def confirm(self, actor, claim, outcome):
        """Call only after authenticated adapter readback. An ACK alone is not verification."""
        self.store._authorize(actor, "dispatch", claim.stream)
        if outcome not in {"applied", "not_applied", "uncertain"}:
            raise Rejected("VALIDATION")
        with self.store.transaction() as db:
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
