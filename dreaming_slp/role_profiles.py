"""Requested model/effort preferences, scoped to one Run and role.

These values do not launch or reconfigure a provider and never claim an
effective model. A later launch adapter must independently check entitlement.
"""
import re

from .model_catalog import assert_model_effort
from .store import Rejected

ROLES = ("lead", "supervisor", "peer")
_TABLE = "requested_role_profiles"


def _context(store, actor, stream, db, *, manage=False):
    store._authorize(actor, "role_profile.write" if manage else "role_profile.read", stream)
    snapshot = store.snapshot(actor, stream, include_instance=True, connection=db, owner_only=True)
    return snapshot


def _open(snapshot):
    state = snapshot["state"]
    return state.get("stopped") is False and state.get("completed") is False


def _rows(db, stream):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (_TABLE,)).fetchone():
        return {}
    return {row["role"]:dict(row) for row in db.execute(
        "SELECT role,revision,model,effort FROM requested_role_profiles WHERE stream=?", (stream,))}


def _public(role, rows):
    row = rows.get(role)
    return {"role":role,"revision":row["revision"] if row else 0,
            "requested":{"provider":"codex","model":row["model"],"effort":row["effort"]} if row and row["model"] else None,
            "effective":None}


def read_profiles(store, actor, stream):
    with store.read_snapshot() as db:
        snap = _context(store, actor, stream, db)
        rows = _rows(db, stream)
        return {"run":stream.removeprefix("run/"),"storeInstance":snap["storeInstance"],
                "generation":snap["generation"],"editable":_open(snap),
                "roles":[_public(role,rows) for role in ROLES]}


def save_profile(store, actor, stream, body, catalog):
    if set(body) != {"role","model","effort","revision","storeInstance","generation"}:
        raise Rejected("VALIDATION")
    role, model, effort = (body[k] for k in ("role","model","effort"))
    clearing = model is None and effort is None
    slot, rev, gen = (body[k] for k in ("storeInstance","revision","generation"))
    if (role not in ROLES or type(slot) is not str or not re.fullmatch("[a-f0-9]{32}", slot)
            or type(rev) is not int or not 0 <= rev < (1<<53)-1 or type(gen) is not int or gen < 1
            or (not clearing and not all(type(x) is str and 0 < len(x) <= 120 for x in (model,effort)))):
        raise Rejected("VALIDATION")

    def check(db):
        snap = _context(store,actor,stream,db,manage=True)
        if slot != snap["storeInstance"]:
            raise Rejected("STORE_INSTANCE_CHANGED")
        if gen != snap["generation"] or not _open(snap):
            raise Rejected("STALE_GENERATION")
        current = _public(role,_rows(db,stream))
        if rev != current["revision"]:
            raise Rejected("PROFILE_CHANGED")
        return current

    # Auth/scope before probing; native I/O does not hold the SQLite write lock.
    with store.read_snapshot() as db:
        check(db)
    if not clearing:
        options = catalog() if callable(catalog) else None
        if not options:
            raise Rejected("MODEL_CATALOG_UNCONFIRMED")
        assert_model_effort(options, model=model, effort=effort)
    with store.transaction() as db:
        current = check(db)
        updated = None if clearing else {"provider":"codex","model":model,"effort":effort}
        if updated == current["requested"]:
            return current
        db.execute("""CREATE TABLE IF NOT EXISTS requested_role_profiles (
            stream TEXT NOT NULL, role TEXT NOT NULL, revision INTEGER NOT NULL,
            model TEXT NOT NULL, effort TEXT NOT NULL, PRIMARY KEY(stream,role))""")
        db.execute("""INSERT INTO requested_role_profiles VALUES(?,?,?,?,?)
                    ON CONFLICT(stream,role) DO UPDATE SET revision=excluded.revision,
                    model=excluded.model, effort=excluded.effort""",(stream,role,rev+1,model or "",effort or ""))
        return _public(role,_rows(db,stream))


def peer_launch_request(db, stream):
    """Read a preference from the same snapshot as the newly claimed launch."""
    peer = _rows(db,stream).get("peer")
    if peer is None or not peer["model"]:
        return None
    return {"provider":"codex","model":peer["model"],"effort":peer["effort"],"revision":peer["revision"]}


def record_launch_profile(db, stream, task, attempt, sequence, profile):
    """Only the dispatcher calls this after its exact native configuration ACK."""
    db.execute("""CREATE TABLE IF NOT EXISTS configured_launch_profiles (
        stream TEXT NOT NULL, task TEXT NOT NULL, attempt INTEGER NOT NULL, sequence INTEGER NOT NULL,
        revision INTEGER NOT NULL, model TEXT NOT NULL, effort TEXT NOT NULL,
        PRIMARY KEY(stream,task,attempt,sequence))""")
    db.execute("INSERT INTO configured_launch_profiles VALUES(?,?,?,?,?,?,?)",
               (stream,task,attempt,sequence,profile["revision"],profile["model"],profile["effort"]))


def launch_profile_readback(db, stream, task, attempt, sequence):
    if not db.execute("""SELECT 1 FROM sqlite_master WHERE type='table'
                      AND name='configured_launch_profiles'""").fetchone():
        return None
    row = db.execute("""SELECT revision,model,effort FROM configured_launch_profiles
        WHERE stream=? AND task=? AND attempt=? AND sequence=?""",(stream,task,attempt,sequence)).fetchone()
    return ({**dict(row),"provider":"codex","evidence":"NATIVE_CONFIGURATION_READBACK","turnModel":None}
            if row else None)
