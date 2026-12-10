"""Single-use owner approval ledger for a local browser fixture write.

Neither this module nor approval opens a browser or sends traffic. The trusted
driver must recheck the claimed permit under the same lock as input dispatch.
An outstanding claim is not authority to retry after losing the response.
"""
from dataclasses import dataclass
from hashlib import sha256
import json
import re
from urllib.parse import urlsplit
from uuid import uuid4

from .browser import _DIGEST, _id, origin
from .store import Rejected, canonical


_PATH = re.compile(r"/[a-zA-Z0-9_-]+(?:/[a-zA-Z0-9_-]+)*\Z")
_INSTANCE = re.compile(r"[a-f0-9]{32}\Z")


def _fingerprint(value):
    return sha256(canonical(value).encode("utf-8")).hexdigest()


def _digest(value):
    if not isinstance(value,str) or not _DIGEST.fullmatch(value):
        raise Rejected("VALIDATION")
    return value


def _target(url):
    normalized = origin(url)
    path = urlsplit(url).path
    # First integration is explicitly loopback, never a signed-in website.
    # Exact canonical host and path, no credentials, escapes, queries or redirects.
    if (not normalized.startswith("http://127.0.0.1:") or len(path)>200 or
            not _PATH.fullmatch(path) or url!=normalized+path):
        raise Rejected("FORM_TARGET_DENIED")
    return normalized,_fingerprint(url)


def form_write_summary(db, run):
    """Count unresolved writes for this Run without exposing browser identities."""
    counts = {"inFlight":0,"unresolved":0}
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='browser_form_permits'").fetchone():
        for status,total in db.execute(
            "SELECT status,COUNT(*) FROM browser_form_permits WHERE run=? "
            "AND status IN ('claimed','uncertain') GROUP BY status",(run,)
        ):
            counts["inFlight" if status=="claimed" else "unresolved"] = total
    return counts


@dataclass(frozen=True)
class FormClaim:
    permit: str
    token: str
    profile: str
    actor: str
    tab: str
    instance: str
    target: str
    body_digest: str


class BrowserFormPermits:
    def __init__(self,browser):
        self.browser = browser
        self.store = browser.store
        with self.store.transaction() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS browser_form_permits (
                id TEXT PRIMARY KEY, profile TEXT NOT NULL, run TEXT NOT NULL, opkey TEXT NOT NULL,
                tab TEXT NOT NULL, approver TEXT NOT NULL, actor TEXT NOT NULL, binding TEXT NOT NULL,
                expires INTEGER NOT NULL, status TEXT NOT NULL CHECK
                    (status IN ('approved','claimed','confirmed','uncertain')),
                token TEXT, outcome_digest TEXT, UNIQUE(profile,run,opkey)
            )""")

    def _instance(self,db,expected):
        if not isinstance(expected,str) or not _INSTANCE.fullmatch(expected):
            raise Rejected("VALIDATION")
        if self.store.instance(db)!=expected:
            raise Rejected("STORE_INSTANCE_CHANGED")

    def _binding(self,db,profile_lease,tab_lease,destination,body_digest):
        profile = self.browser._matching_profile(db,profile_lease)
        tab = self.browser._tab(db,profile,tab_lease)
        target_origin,target_digest = _target(destination)
        self.browser._route(profile,destination)
        if tab["last_origin"]!=target_origin:
            raise Rejected("FORM_ORIGIN_CHANGED")
        run = db.execute("SELECT generation,state FROM aggregates WHERE stream=?",
                         ("run/"+tab["run_id"],)).fetchone()
        if run is None:
            raise Rejected("FORM_RUN_NOT_OPEN")
        state = json.loads(run["state"])
        if (not isinstance(state,dict) or state.get("stopped") is not False or
                state.get("completed") is not False):
            raise Rejected("FORM_RUN_NOT_OPEN")
        scope = _fingerprint([profile["id"],profile["generation"],tab["id"],tab["generation"],
                              tab["owner"],tab["native_target"],tab["run_id"],run["generation"],
                              target_digest,_digest(body_digest)])
        return profile,tab,scope

    def approve(self,owner,*,profile_lease,tab_lease,key,destination,body_digest,expires,expected_instance):
        self.browser._auth(owner,"form.approve",profile_lease.profile_id)
        key = _id(key)
        with self.store.transaction() as db:
            self._instance(db,expected_instance)
            profile,tab,binding = self._binding(db,profile_lease,tab_lease,destination,body_digest)
            if owner.subject!=profile["owner"]:
                raise Rejected("SCOPE_DENIED")
            now = int(self.browser.clock())
            if type(expires) is not int or not now<expires<=now+120:
                raise Rejected("FORM_APPROVAL_EXPIRY")
            prior = db.execute("SELECT * FROM browser_form_permits WHERE profile=? AND run=? AND opkey=?",
                               (profile["id"],tab["run_id"],key)).fetchone()
            if prior:
                if (prior["binding"],prior["expires"])!=(binding,expires):
                    raise Rejected("FORM_INTENT_CONFLICT")
                return {"permitId":prior["id"],"status":prior["status"]}
            permit = uuid4().hex
            db.execute("""INSERT INTO browser_form_permits
                (id,profile,run,opkey,tab,approver,actor,binding,expires,status)
                VALUES(?,?,?,?,?,?,?,?,?,'approved')""",
                (permit,profile["id"],tab["run_id"],key,tab["id"],owner.subject,tab["owner"],binding,expires))
            return {"permitId":permit,"status":"approved"}

    def _row(self,db,permit,profile,actor,tab):
        row = db.execute("SELECT * FROM browser_form_permits WHERE id=? AND profile=? AND actor=? AND tab=?",
                         (_id(permit),profile,actor,tab)).fetchone()
        if row is None:
            raise Rejected("FORM_PERMIT_UNAVAILABLE")
        return row

    def claim(self,actor,*,profile_lease,tab_lease,permit,destination,body_digest,expected_instance):
        self.browser._auth(actor,"input",profile_lease.profile_id)
        self.browser._auth(actor,"form.dispatch",profile_lease.profile_id)
        with self.store.transaction() as db:
            self._instance(db,expected_instance)
            profile,tab,binding = self._binding(db,profile_lease,tab_lease,destination,body_digest)
            if tab["owner"]!=actor.subject:
                raise Rejected("SCOPE_DENIED")
            row = self._row(db,permit,profile["id"],actor.subject,tab["id"])
            if row["status"]!="approved" or row["binding"]!=binding:
                raise Rejected("FORM_PERMIT_UNAVAILABLE")
            if row["expires"]<=int(self.browser.clock()):
                raise Rejected("FORM_PERMIT_EXPIRED")
            token = uuid4().hex
            db.execute("UPDATE browser_form_permits SET status='claimed',token=? WHERE id=?",(token,permit))
            return FormClaim(permit,token,profile["id"],actor.subject,tab["id"],expected_instance,
                             destination,body_digest)

    def _dispatch_once(self,actor,claim,*,profile_lease,tab_lease,send):
        """Trusted driver only. Validate and keep the input/Run fence through I/O.

        The earlier claim is committed, so process loss never returns a permit
        to the approved state. Nothing may reuse a claimed token after restart.
        """
        self.browser._auth(actor,"input",claim.profile)
        self.browser._auth(actor,"form.dispatch",claim.profile)
        if actor.subject!=claim.actor or not callable(send):
            raise Rejected("SCOPE_DENIED")
        with self.store.transaction() as db:
            self._instance(db,claim.instance)
            profile,tab,binding = self._binding(db,profile_lease,tab_lease,claim.target,claim.body_digest)
            row = self._row(db,claim.permit,profile["id"],actor.subject,tab["id"])
            if row["status"]!="claimed" or row["token"]!=claim.token or row["binding"]!=binding:
                raise Rejected("FORM_PERMIT_UNAVAILABLE")
            if row["expires"]<=int(self.browser.clock()):
                raise Rejected("FORM_PERMIT_EXPIRED")
            try:
                receipt = send(tab["native_target"])
                if receipt is not None:
                    _digest(receipt)
            except Exception:
                receipt = None
            return self._settle(db,claim,receipt)

    @staticmethod
    def _settle(db,claim,receipt_digest):
        status = "confirmed" if receipt_digest is not None else "uncertain"
        db.execute("UPDATE browser_form_permits SET status=?,outcome_digest=?,token=NULL WHERE id=?",
                   (status,receipt_digest,claim.permit))
        return {"permitId":claim.permit,"status":status}

    def finish(self,worker,claim,*,receipt_digest=None):
        if type(claim) is not FormClaim:
            raise Rejected("VALIDATION")
        self.browser._auth(worker,"form.dispatch",claim.profile)
        if worker.subject!=claim.actor:
            raise Rejected("SCOPE_DENIED")
        if receipt_digest is not None:
            _digest(receipt_digest)
        with self.store.transaction() as db:
            self._instance(db,claim.instance)
            row = self._row(db,claim.permit,claim.profile,claim.actor,claim.tab)
            if row["status"]!="claimed" or row["token"]!=claim.token:
                raise Rejected("FORM_PERMIT_UNAVAILABLE")
            return self._settle(db,claim,receipt_digest)
