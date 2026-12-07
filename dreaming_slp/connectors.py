"""Credential references and epoch fences for explicitly configured connectors."""
from dataclasses import dataclass, field
import json
import re

from .store import Rejected, Store


_ID = re.compile(r"[a-zA-Z0-9._-]{1,100}\Z")
_REF = re.compile(r"vault:[a-zA-Z0-9._-]{1,100}\Z")


def _id(value, pattern=_ID):
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise Rejected("VALIDATION")
    return value


@dataclass(frozen=True)
class Credential:
    expires: int
    access_token: str = field(repr=False)


@dataclass(frozen=True)
class Permit:
    connector: str
    scope: str
    epoch: int
    subject: str
    run_generation: int
    store_instance: str = field(repr=False)


class Connectors:
    def __init__(self, store):
        self.store = store
        with store.transaction() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS connector_grants(
                id TEXT NOT NULL,scope TEXT NOT NULL,owner TEXT NOT NULL,
                reference TEXT NOT NULL,epoch INTEGER NOT NULL,enabled INTEGER NOT NULL,
                PRIMARY KEY(id,scope))""")

    def fence_restored(self, actor):
        """A database copy does not carry access to the original vault."""
        self.store._authorize(actor,"checkpoint.restore","system")
        with self.store.transaction() as db:
            count = db.execute("SELECT count(*) FROM connector_grants WHERE enabled=1").fetchone()[0]
            db.execute("""UPDATE connector_grants SET enabled=0,reference='',epoch=epoch+1
                WHERE enabled=1 OR reference<>''""")
            return count

    def configure(self, actor, connector, scope, reference, *, expected_epoch=0):
        connector, scope, reference = _id(connector), _id(scope), _id(reference, _REF)
        self.store._authorize(actor, "connector.manage", "run/" + scope)
        if type(expected_epoch) is not int:
            raise Rejected("VALIDATION")
        with self.store.transaction() as db:
            old = db.execute("SELECT * FROM connector_grants WHERE id=? AND scope=?", (connector, scope)).fetchone()
            if old and old["owner"] != actor.subject:
                raise Rejected("SCOPE_DENIED")
            epoch = old["epoch"] if old else 0
            if epoch != expected_epoch:
                raise Rejected("STALE_GENERATION")
            db.execute("INSERT INTO connector_grants VALUES(?,?,?,?,?,1) ON CONFLICT(id,scope) DO UPDATE SET "
                       "reference=excluded.reference,epoch=excluded.epoch,enabled=1",
                       (connector, scope, actor.subject, reference, epoch + 1))
            return epoch + 1

    def revoke(self, actor, connector, scope, *, epoch):
        connector, scope = _id(connector), _id(scope)
        self.store._authorize(actor, "connector.manage", "run/" + scope)
        if type(epoch) is not int:
            raise Rejected("VALIDATION")
        with self.store.transaction() as db:
            row = db.execute("SELECT * FROM connector_grants WHERE id=? AND scope=?", (connector, scope)).fetchone()
            if not row or row["owner"] != actor.subject:
                raise Rejected("SCOPE_DENIED")
            if row["epoch"] != epoch:
                raise Rejected("STALE_GENERATION")
            db.execute("UPDATE connector_grants SET epoch=epoch+1,enabled=0 WHERE id=? AND scope=?", (connector, scope))
            return epoch + 1

    @staticmethod
    def _run_generation(db, scope):
        row = db.execute("SELECT generation,state FROM aggregates WHERE stream=?", ("run/" + scope,)).fetchone()
        if row is None:
            raise Rejected("CONNECTOR_RUN_NOT_OPEN")
        try:
            state = json.loads(row["state"])
        except (ValueError, RecursionError):
            raise Rejected("CONNECTOR_RUN_NOT_OPEN") from None
        if (not isinstance(state,dict) or state.get("stopped") is not False or
                state.get("completed") is not False or type(row["generation"]) is not int or row["generation"] < 1):
            raise Rejected("CONNECTOR_RUN_NOT_OPEN")
        return row["generation"]

    def queue(self, worker, connector, scope):
        connector, scope = _id(connector), _id(scope)
        self.store._authorize(worker, "connector.invoke." + connector, "run/" + scope)
        with self.store.transaction() as db:
            row = db.execute("SELECT epoch,enabled FROM connector_grants WHERE id=? AND scope=?", (connector, scope)).fetchone()
            if not row or not row["enabled"]:
                raise Rejected("CREDENTIAL_REVOKED")
            return Permit(connector, scope, row["epoch"], worker.subject,
                          self._run_generation(db,scope),Store.instance(db))

    def _check(self, db, permit):
        if permit.store_instance != Store.instance(db):
            raise Rejected("CREDENTIAL_REVOKED")
        row = db.execute("SELECT * FROM connector_grants WHERE id=? AND scope=?", (permit.connector, permit.scope)).fetchone()
        if not row or not row["enabled"] or row["epoch"] != permit.epoch:
            raise Rejected("CREDENTIAL_REVOKED")
        if self._run_generation(db,permit.scope) != permit.run_generation:
            raise Rejected("STALE_GENERATION")
        return row["reference"]

    def call(self, worker, permit, *, now, load, refresh, send):
        """Authorize before/after credential refresh. The trusted send accepts its epoch fence.

        The callback must synchronously enqueue only dispatch of the specified connector, not
        persist the credential or serialize it into a receipt. Network completion is external.
        """
        if not isinstance(permit, Permit) or type(now) is not int:
            raise Rejected("VALIDATION")
        self.store._authorize(worker, "connector.invoke." + _id(permit.connector), "run/" + _id(permit.scope))
        if worker.subject != permit.subject:
            raise Rejected("SCOPE_DENIED")
        with self.store.transaction() as db:
            reference = self._check(db, permit)
        try:
            credential = load(reference)
        except Exception:
            raise Rejected("AUTH_REQUIRED") from None
        if type(credential) is not Credential or not self._valid(credential, now):
            # A vault read may outlive a Run Stop or grant revocation. Do not
            # start a refresh after an already recorded loss of authority.
            with self.store.transaction() as db:
                self._check(db, permit)
            try:
                credential = refresh(reference)
            except Exception:
                raise Rejected("AUTH_REQUIRED") from None
        if type(credential) is not Credential or not self._valid(credential, now):
            raise Rejected("AUTH_REQUIRED")
        with self.store.transaction() as db:
            self._check(db, permit)
            try:
                status = send(credential.access_token, permit.epoch)
            except Exception:
                raise Rejected("OUTCOME_UNCERTAIN") from None
            if type(status) is not bool:
                raise Rejected("OUTCOME_UNCERTAIN")
            return {"status": "dispatched" if status else "not_dispatched", "epoch": permit.epoch}

    @staticmethod
    def _valid(credential, now):
        return (type(credential.expires) is int and credential.expires > now and
                isinstance(credential.access_token, str) and bool(credential.access_token) and
                len(credential.access_token) <= 32768 and not any(ord(c) < 32 for c in credential.access_token))
