"""Durable, local M12 trigger scheduling. No network listener or shell execution."""
from __future__ import annotations

from contextlib import contextmanager, nullcontext
import datetime as dt
from dataclasses import dataclass
from hashlib import sha256
import hmac
import json
import re
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .store import Rejected, canonical

UTC = dt.timezone.utc
_MAX_DAYS = 3660
_MAX_BODY = 65536
_MAX_ATTEMPTS = 5
_WEBHOOK_MAX_AGE = 300
_TERMINAL_WAKE_DENIALS = {code.upper():code for code in ("bot_paused","budget_exhausted","recovery_event_fenced",
    "wake_target_epoch_unknown","wake_target_epoch_changed")}
_TERMINAL_WAKE_REASONS = {*_TERMINAL_WAKE_DENIALS.values(), "delivery-expired"}
_SCHEDULE_SUPPRESSION_LABELS = {
    "bot_paused":"BOT_PAUSED",
    "budget_exhausted":"BUDGET_EXHAUSTED",
    "wake_target_epoch_changed":"BOT_POLICY_CHANGED",
    "wake_target_epoch_unknown":"BOT_POLICY_UNKNOWN",
    "retry-limit":"RETRY_EXHAUSTED",
    "recovery_event_fenced":"RECOVERY_FENCED",
    "generation-fenced":"SCHEDULE_CHANGED",
}
_MAX_TIMESTAMP = 253370764799  # 9998-12-31T23:59:59Z; leaves room for timezone/calendar math.
_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}\Z")
_SIGNATURE = re.compile(r"v1=[0-9a-f]{64}\Z")
_RUN_COMPLETED_EVENT = "kernel.run.completed"


def _token(value):
    if not isinstance(value, str) or not _TOKEN.fullmatch(value):
        raise Rejected("VALIDATION")
    return value


def _timestamp(value):
    if type(value) is not int or not 0 <= value <= _MAX_TIMESTAMP:
        raise Rejected("VALIDATION")
    return value


def _integer(value, minimum, maximum):
    if type(value) is not int or not minimum <= value <= maximum:
        raise Rejected("VALIDATION")
    return value


def _datetime(value, zone=UTC):
    # datetime arithmetic works before 1970 too (needed for local offsets),
    # without platform-specific C timestamp range limitations.
    return (dt.datetime(1970, 1, 1, tzinfo=UTC) + dt.timedelta(seconds=value)).astimezone(zone)


@dataclass(frozen=True)
class Daily:
    timezone: str
    hour: int
    minute: int
    missed: str = "coalesce"
    catch_up_limit: int = 3
    grace_seconds: int = 60

    def validate(self):
        if not isinstance(self.timezone, str) or not self.timezone or len(self.timezone) > 128:
            raise Rejected("VALIDATION")
        try:
            zone = UTC if self.timezone == "UTC" else ZoneInfo(self.timezone)
        except (ZoneInfoNotFoundError, ValueError):
            raise Rejected("TIMEZONE_UNAVAILABLE") from None
        _integer(self.hour, 0, 23)
        _integer(self.minute, 0, 59)
        _integer(self.catch_up_limit, 1, 30)
        _integer(self.grace_seconds, 0, 3600)
        if self.missed not in ("skip", "coalesce", "catch-up"):
            raise Rejected("VALIDATION")
        return zone


@dataclass(frozen=True)
class Tick:
    instant: int
    local: str


@dataclass(frozen=True)
class OwnedTarget:
    """Exact trigger/Bot scope captured by a trusted local operator."""
    owner: str
    bot: str
    kind: str
    generation: int

    def __post_init__(self):
        _token(self.owner)
        _token(self.bot)
        if self.kind not in ("schedule","webhook","local_event"):
            raise Rejected("VALIDATION")
        _integer(self.generation,1,2**63-1)


@dataclass(frozen=True)
class Claim:
    trigger_id: str
    event_key: str
    token: str
    generation: int
    wake_id: str


@dataclass(frozen=True)
class WakeIntent:
    wake_id: str
    trigger_id: str
    target_bot: str
    event_key: str
    target_epoch: int | None


def _daily_tick(date, schedule, zone):
    """DST rule: skip nonexistent wall time; run only the earlier repeated instant."""
    wall = dt.datetime.combine(date, dt.time(schedule.hour, schedule.minute))
    candidates = []
    for fold in (0, 1):
        local = wall.replace(tzinfo=zone, fold=fold)
        instant = local.astimezone(UTC)
        if instant.astimezone(zone).replace(tzinfo=None) == wall:
            candidates.append((instant, local))
    if not candidates:
        return None
    instant, local = min(candidates)
    return Tick(int((instant - dt.datetime(1970, 1, 1, tzinfo=UTC)).total_seconds()), local.isoformat())


def preview_schedule(schedule, after, count=5):
    """Strictly after a UTC instant; same evaluator as collection."""
    if not isinstance(schedule, Daily):
        raise Rejected("VALIDATION")
    after = _timestamp(after)
    count = _integer(count, 1, 30)
    zone = schedule.validate()
    start = _datetime(after, zone).date()
    result = []
    for n in range(90):
        tick = _daily_tick(start + dt.timedelta(days=n), schedule, zone)
        if tick and after < tick.instant <= _MAX_TIMESTAMP:
            result.append(tick)
            if len(result) == count:
                return result
    raise Rejected("NO_SCHEDULE_OCCURRENCE")


def _due(schedule, after, now):
    if after >= now:
        return []
    zone = schedule.validate()
    start = _datetime(after, zone).date()
    finish = _datetime(now, zone).date()
    days = (finish - start).days
    if days > _MAX_DAYS:
        raise Rejected("BACKLOG_LIMIT")
    result = []
    for n in range(days + 1):
        tick = _daily_tick(start + dt.timedelta(days=n), schedule, zone)
        if tick and after < tick.instant <= now:
            result.append(tick)
    return result


def _select_due(schedule, cursor, now):
    due = _due(schedule, cursor, now)
    if schedule.missed == "skip":
        chosen = [tick for tick in due if now - tick.instant <= schedule.grace_seconds]
    elif schedule.missed == "coalesce":
        chosen = due[-1:]
    else:
        chosen = due[-schedule.catch_up_limit:]
    remaining = {tick.instant for tick in chosen}
    return chosen, [tick.instant for tick in due if tick.instant not in remaining]


def _unduplicated_pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError("duplicate")
        result[key] = value
    return result


class Automation:
    """Automation ledger; only trusted adapters construct callers and resolve secrets."""

    def __init__(self, store, *, secret_resolver=None, initialize=True):
        self.store = store
        self._secret_resolver = secret_resolver
        if not initialize:
            return
        with store.transaction() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS automation_triggers (
                id TEXT PRIMARY KEY, owner TEXT NOT NULL, kind TEXT NOT NULL, rule TEXT NOT NULL,
                target_bot TEXT NOT NULL, auth_ref TEXT, generation INTEGER NOT NULL,
                enabled INTEGER NOT NULL CHECK(enabled IN (0,1)), cursor INTEGER NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS automation_webhook_rotations (
                trigger_id TEXT NOT NULL, generation INTEGER NOT NULL, actor TEXT NOT NULL,
                observed_at INTEGER NOT NULL, suppressed INTEGER NOT NULL,
                PRIMARY KEY(trigger_id,generation))""")
            db.execute("""CREATE TABLE IF NOT EXISTS automation_occurrences (
                trigger_id TEXT NOT NULL, event_key TEXT NOT NULL, generation INTEGER NOT NULL,
                instant INTEGER NOT NULL, intended_local TEXT, fingerprint TEXT NOT NULL, auth_verdict TEXT NOT NULL,
                state TEXT NOT NULL, wake_id TEXT NOT NULL UNIQUE, run_id TEXT, lease_token TEXT,
                lease_actor TEXT, lease_until INTEGER, attempt INTEGER NOT NULL DEFAULT 0,
                next_attempt INTEGER NOT NULL, suppress_reason TEXT, lease_issued_at INTEGER, target_epoch INTEGER,
                PRIMARY KEY(trigger_id,event_key))""")
            columns = {row["name"] for row in db.execute("PRAGMA table_info(automation_occurrences)")}
            if "lease_issued_at" not in columns:
                db.execute("ALTER TABLE automation_occurrences ADD COLUMN lease_issued_at INTEGER")
            if "target_epoch" not in columns:
                db.execute("ALTER TABLE automation_occurrences ADD COLUMN target_epoch INTEGER")
            db.execute("""CREATE INDEX IF NOT EXISTS automation_due
                ON automation_occurrences(trigger_id,generation,state,next_attempt,instant,event_key)""")
            db.execute("""CREATE INDEX IF NOT EXISTS automation_recent_suppressed
                ON automation_occurrences(trigger_id,generation,instant DESC,event_key DESC)
                WHERE state='suppressed'""")
            db.execute("""CREATE INDEX IF NOT EXISTS automation_woken_run
                ON automation_occurrences(run_id) WHERE state='woken'""")
            db.execute("""CREATE INDEX IF NOT EXISTS automation_woken_schedule
                ON automation_occurrences(trigger_id,instant DESC) WHERE state='woken'""")
            db.execute("""CREATE INDEX IF NOT EXISTS automation_bot_schedules
                ON automation_triggers(target_bot,owner,kind,id)""")
            db.execute("""CREATE TABLE IF NOT EXISTS automation_sweeps (
                trigger_id TEXT NOT NULL, old_cursor INTEGER NOT NULL, new_cursor INTEGER NOT NULL,
                policy TEXT NOT NULL, skipped TEXT NOT NULL,
                PRIMARY KEY(trigger_id,old_cursor,new_cursor))""")
            db.execute("""CREATE TABLE IF NOT EXISTS automation_state_changes (
                trigger_id TEXT NOT NULL, generation INTEGER NOT NULL, actor TEXT NOT NULL,
                enabled INTEGER NOT NULL, occurred_at INTEGER NOT NULL,
                PRIMARY KEY(trigger_id,generation))""")

    def _authorize(self, actor, action, trigger_id):
        self.store._authorize(actor, action, "trigger/" + _token(trigger_id))

    @staticmethod
    def _trigger(db, trigger_id):
        result = db.execute("SELECT * FROM automation_triggers WHERE id=?", (trigger_id,)).fetchone()
        if result is None:
            raise Rejected("NOT_FOUND")
        return result

    @staticmethod
    def _require_target(db, trigger, expected):
        if expected is None:
            return
        if type(expected) is not OwnedTarget:
            raise Rejected("VALIDATION")
        if trigger["owner"] != expected.owner:
            raise Rejected("SCOPE_DENIED")
        if (trigger["kind"],trigger["target_bot"]) != (expected.kind,expected.bot):
            code = {"schedule":"SCHEDULE_TARGET_MISMATCH","webhook":"WEBHOOK_TARGET_MISMATCH",
                    "local_event":"LOCAL_EVENT_TARGET_MISMATCH"}
            raise Rejected(code[expected.kind])
        profile = db.execute("SELECT owner FROM bot_profiles WHERE id=?",(expected.bot,)).fetchone()
        if not profile or profile["owner"] != expected.owner:
            raise Rejected("SCOPE_DENIED")
        if trigger["generation"] != expected.generation:
            raise Rejected("STALE_GENERATION")

    def _create(self, actor, trigger_id, kind, rule, target_bot, now, auth_ref=None):
        self._authorize(actor, "manage", trigger_id)
        self.store._authorize(actor, "wake", "bot/" + _token(target_bot))
        now = _timestamp(now)
        with self.store.transaction() as db:
            if db.execute("SELECT 1 FROM automation_triggers WHERE id=?", (trigger_id,)).fetchone():
                raise Rejected("ALREADY_EXISTS")
            self._insert_trigger(db, actor, trigger_id, kind, canonical(rule), target_bot, now, auth_ref)

    @staticmethod
    def _insert_trigger(db, actor, trigger_id, kind, rule, target_bot, now, auth_ref=None):
        db.execute("INSERT INTO automation_triggers VALUES (?,?,?,?,?,?,1,1,?)",
                   (trigger_id, actor.subject, kind, rule, target_bot, auth_ref, now))
        db.execute("INSERT INTO automation_state_changes VALUES (?,1,?,1,?)", (trigger_id, actor.subject, now))

    def save_schedule(self, actor, trigger_id, target_bot, schedule, *, now):
        preview = preview_schedule(schedule, now)
        self._create(actor, trigger_id, "schedule", vars(schedule), target_bot, now)
        return preview

    def save_webhook(self, actor, trigger_id, target_bot, event_type, auth_ref, *, now):
        self._create(actor, trigger_id, "webhook", {"eventType": _token(event_type)}, target_bot, now, _token(auth_ref))

    def rotate_webhook_reference(self, actor, trigger_id, target_bot, auth_ref, *,
                                 now, expected_generation, expected_instance):
        """Switch an owned trigger to a different host-managed secret reference."""
        self._authorize(actor,"manage",trigger_id)
        self.store._authorize(actor,"bot.manage","bot/" + _token(target_bot))
        auth_ref, now = _token(auth_ref), _timestamp(now)
        if (not isinstance(expected_instance,str) or not re.fullmatch(r"[a-f0-9]{32}",expected_instance)
                or type(expected_generation) is not int or not 1 <= expected_generation < 2**63-1):
            raise Rejected("VALIDATION")
        with self.store.transaction() as db:
            # The explicit store check also fences copied/restored data.
            if self.store.instance(db) != expected_instance:
                raise Rejected("STORE_INSTANCE_CHANGED")
            trigger = self._trigger(db,trigger_id)
            target = OwnedTarget(actor.subject,target_bot,"webhook",expected_generation)
            self._require_target(db,trigger,target)
            if auth_ref == trigger["auth_ref"]:
                raise Rejected("WEBHOOK_REFERENCE_UNCHANGED")
            if now < trigger["cursor"]:
                raise Rejected("STALE_WEBHOOK_CLOCK")
            generation = expected_generation + 1
            db.execute("UPDATE automation_triggers SET auth_ref=?,generation=?,cursor=? WHERE id=?",
                       (auth_ref,generation,now,trigger_id))
            fenced = db.execute("""UPDATE automation_occurrences SET state='suppressed',
                suppress_reason='generation-fenced' WHERE trigger_id=? AND state IN ('pending','claimed')""",
                (trigger_id,)).rowcount
            db.execute("INSERT INTO automation_webhook_rotations VALUES (?,?,?,?,?)",
                       (trigger_id,generation,actor.subject,now,fenced))
            db.execute("INSERT INTO automation_state_changes VALUES (?,?,?,?,?)",
                       (trigger_id,generation,actor.subject,trigger["enabled"],now))
            return {"generation":generation,"suppressedCount":fenced,"enabled":bool(trigger["enabled"])}

    def save_local_subscription(self, actor, trigger_id, target_bot, source, event_type, *, now, source_run=None):
        """Bind an internal producer and one event type to an owned Bot."""
        from .bots import Bots

        self._authorize(actor, "manage", trigger_id)
        bot_scope = "bot/" + _token(target_bot)
        self.store._authorize(actor, "bot.manage", bot_scope)
        self.store._authorize(actor, "wake", bot_scope)
        source, event_type, now = _token(source), _token(event_type), _timestamp(now)
        if (event_type == _RUN_COMPLETED_EVENT) != (source_run is not None):
            raise Rejected("VALIDATION")
        self.store._authorize(actor, "subscribe", "source/" + source)
        with self.store.transaction() as db:
            if Bots._profile(db,target_bot)["owner"] != actor.subject:
                raise Rejected("SCOPE_DENIED")
            if db.execute("SELECT 1 FROM automation_triggers WHERE id=?", (trigger_id,)).fetchone():
                raise Rejected("ALREADY_EXISTS")
            rule = {"source":source,"eventType":event_type}
            if source_run is not None:
                from .kernel import identifier

                stream = "run/" + identifier(source_run)
                current = self.store.snapshot(actor,stream,connection=db,owner_only=True)
                if current["state"].get("completed") or current["state"].get("stopped"):
                    raise Rejected("RUN_SOURCE_NOT_OPEN")
                rule.update(runStream=stream,runGeneration=current["generation"])
            self._insert_trigger(db,actor,trigger_id,"local_event",canonical(rule),target_bot,now)

    def _local_ingress(self, actor, db, trigger_id, generation):
        _integer(generation,1,2**63-1)
        trigger = self._trigger(db,trigger_id)
        if trigger["kind"] != "local_event":
            raise Rejected("WRONG_TRIGGER_KIND")
        rule = json.loads(trigger["rule"])
        if rule["source"] != actor.subject:
            raise Rejected("SCOPE_DENIED")
        self._require_target(db,trigger,OwnedTarget(trigger["owner"],trigger["target_bot"],"local_event",generation))
        if not trigger["enabled"]:
            raise Rejected("TRIGGER_PAUSED")
        return trigger, rule

    def _accept_local(self, db, trigger, rule, event, now):
        fingerprint = sha256(canonical([rule["source"],rule["eventType"],event]).encode()).hexdigest()
        return self._accept(db,trigger,"local:"+fingerprint,now,None,fingerprint,"internal",now)

    def receive_local_event(self, actor, trigger_id, event_id, event_type, *, now, generation):
        """Accept an ID from a trusted producer; never accept a command or event payload."""
        self._authorize(actor,"ingress",trigger_id)
        event_id, event_type, now = _token(event_id), _token(event_type), _timestamp(now)
        with self.store.transaction() as db:
            trigger, rule = self._local_ingress(actor,db,trigger_id,generation)
            if rule["eventType"] != event_type:
                raise Rejected("INVALID_DELIVERY")
            if event_type == _RUN_COMPLETED_EVENT:
                raise Rejected("KERNEL_EVENT_PROOF_REQUIRED")
            return self._accept_local(db,trigger,rule,event_id,now)

    def receive_run_completion(self, actor, trigger_id, *, now, generation, expected_target=None):
        """Queue only the stored completion of the one bound Run; no renderer event input."""
        self._authorize(actor,"ingress",trigger_id)
        now = _timestamp(now)
        with self.store.transaction() as db:
            trigger, rule = self._local_ingress(actor,db,trigger_id,generation)
            self._require_target(db,trigger,expected_target)
            if rule["eventType"] != _RUN_COMPLETED_EVENT:
                raise Rejected("WRONG_EVENT_TYPE")
            stream = rule["runStream"]
            current = self.store.snapshot(actor,stream,connection=db)
            if current["state"].get("createdBy") != trigger["owner"]:
                raise Rejected("SCOPE_DENIED")
            if current["generation"] != rule["runGeneration"]:
                raise Rejected("STALE_RUN_SOURCE")
            if current["state"].get("completed") is not True or current["state"].get("stopped"):
                raise Rejected("RUN_SOURCE_NOT_COMPLETED")
            row = db.execute("SELECT event,body FROM events WHERE stream=? AND seq=?",
                             (stream,current["sequence"])).fetchone()
            if not row or row["event"] != "CompleteRun":
                raise Rejected("KERNEL_EVENT_PROOF_REQUIRED")
            proof = json.loads(row["body"])
            if (proof.get("stream"),proof.get("sequence"),proof.get("generation"),proof.get("data",{}).get("status")) != (
                    stream,current["sequence"],current["generation"],"COMPLETED"):
                raise Rejected("KERNEL_EVENT_PROOF_REQUIRED")
            return self._accept_local(db,trigger,rule,[stream,current["sequence"],current["generation"]],now)

    def _require_dispatch_target(self, actor, db, trigger, expected):
        self._require_target(db,trigger,expected)
        if trigger["kind"] != "local_event":
            return
        if type(expected) is not OwnedTarget:
            raise Rejected("LOCAL_EVENT_TARGET_REQUIRED")
        scope = "bot/" + expected.bot
        self._authorize(actor,"dispatch",trigger["id"])
        self.store._authorize(actor,"wake",scope)
        self.store._authorize(actor,"bot.wake",scope)

    @staticmethod
    def _select_occurrence(db, trigger_id, event_key):
        return db.execute("SELECT * FROM automation_occurrences WHERE trigger_id=? AND event_key=?",
                          (trigger_id, event_key)).fetchone()

    @staticmethod
    def _receipt(row):
        return {
            "triggerId": row["trigger_id"], "eventKey": row["event_key"],
            "generation": row["generation"], "instant": row["instant"],
            "intendedLocal": row["intended_local"], "status": row["state"],
            "wakeId": row["wake_id"], "runId": row["run_id"], "authVerdict": row["auth_verdict"],
            "attempts": row["attempt"], "suppressReason": row["suppress_reason"],
        }

    def _accept(self, db, trigger, event_key, instant, local, digest, verdict, now):
        old = self._select_occurrence(db, trigger["id"], event_key)
        if old:
            if old["fingerprint"] != digest:
                raise Rejected("IDEMPOTENCY_CONFLICT")
            return self._receipt(old)
        if not trigger["enabled"]:
            raise Rejected("TRIGGER_PAUSED")
        wake_id = sha256(canonical([trigger["id"], event_key]).encode()).hexdigest()
        # Capture authority at acceptance, not at eventual dispatch. Optional
        # for standalone scheduling; LocalRuntime requires this bound epoch.
        bot = None
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='bot_profiles'").fetchone():
            bot = db.execute("SELECT epoch FROM bot_profiles WHERE id=?", (trigger["target_bot"],)).fetchone()
        db.execute("""INSERT INTO automation_occurrences
            (trigger_id,event_key,generation,instant,intended_local,fingerprint,auth_verdict,state,wake_id,next_attempt,target_epoch)
            VALUES (?,?,?,?,?,?,?,'pending',?,?,?)""",
                   (trigger["id"],event_key,trigger["generation"],instant,local,digest,verdict,wake_id,now,
                    None if bot is None else bot["epoch"]))
        return self._receipt(self._select_occurrence(db, trigger["id"], event_key))

    def collect_due(self, actor, trigger_id, *, now, expected_target=None):
        self._authorize(actor, "collect", trigger_id)
        now = _timestamp(now)
        with self.store.transaction() as db:
            trigger = self._trigger(db, trigger_id)
            self._require_target(db,trigger,expected_target)
            if trigger["kind"] != "schedule":
                raise Rejected("WRONG_TRIGGER_KIND")
            if not trigger["enabled"] or now <= trigger["cursor"]:
                return {"occurrences": [], "skipped": [], "cursor": trigger["cursor"]}
            schedule = Daily(**json.loads(trigger["rule"]))
            chosen, skipped = _select_due(schedule, trigger["cursor"], now)
            receipts = [self._accept(db, trigger, f"tick:{tick.instant}", tick.instant, tick.local,
                                     str(tick.instant), "internal", now) for tick in chosen]
            if skipped:
                db.execute("INSERT INTO automation_sweeps VALUES (?,?,?,?,?)",
                           (trigger_id, trigger["cursor"], now, schedule.missed, canonical(skipped)))
            db.execute("UPDATE automation_triggers SET cursor=? WHERE id=?", (now, trigger_id))
            return {"occurrences": receipts, "skipped": skipped, "cursor": now}

    @staticmethod
    def _signature_input(trigger_id, signed_at, body):
        return b"dreaming-slp-webhook-v1\n" + trigger_id.encode("ascii") + b"\n" + str(signed_at).encode() + b"\n" + body

    def receive_webhook(self, actor, trigger_id, body, *, signed_at, signature, now, expected_target=None,
                        expected_instance=None):
        """Verify a signed event outside the writer, then commit under the exact original policy."""
        self._authorize(actor, "ingress", trigger_id)
        signed_at, now = _timestamp(signed_at), _timestamp(now)
        if not isinstance(body, bytes) or len(body) > _MAX_BODY:
            raise Rejected("INVALID_DELIVERY")
        if not isinstance(signature, str) or not _SIGNATURE.fullmatch(signature) or not -30 <= now - signed_at <= _WEBHOOK_MAX_AGE:
            raise Rejected("AUTH_DENIED")

        def read_policy(db):
            trigger = self._trigger(db, trigger_id)
            self._require_target(db,trigger,expected_target)
            if trigger["kind"] != "webhook":
                raise Rejected("WRONG_TRIGGER_KIND")
            if not trigger["enabled"]:
                raise Rejected("TRIGGER_PAUSED")
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='automation_webhook_rotations'").fetchone():
                rotated_at = db.execute("SELECT MAX(observed_at) FROM automation_webhook_rotations WHERE trigger_id=?",
                                        (trigger_id,)).fetchone()[0]
                if rotated_at is not None and signed_at < rotated_at:
                    raise Rejected("AUTH_DENIED")
            return trigger

        with self.store.read_snapshot() as db:
            instance = self.store.instance(db)
            if expected_instance is not None and instance != expected_instance:
                raise Rejected("STORE_INSTANCE_CHANGED")
            initial = read_policy(db)
        # The injected vault may be slow or unavailable. Do not hold either
        # a writer lock or a read transaction over its callback.
        try:
            secret = self._secret_resolver(initial["auth_ref"]) if self._secret_resolver is not None else None
        except Exception:
            raise Rejected("AUTH_UNAVAILABLE") from None
        if not isinstance(secret, bytes) or len(secret) < 32:
            raise Rejected("AUTH_UNAVAILABLE")
        digest = hmac.new(secret, self._signature_input(trigger_id, signed_at, body), sha256).hexdigest()
        if not hmac.compare_digest(signature,"v1=" + digest):
            raise Rejected("AUTH_DENIED")
        try:
            event = json.loads(body.decode("utf-8"), object_pairs_hook=_unduplicated_pairs)
        except (ValueError, RecursionError):
            raise Rejected("INVALID_DELIVERY") from None
        if (not isinstance(event, dict) or set(event) != {"id", "type", "version"}
                or type(event["version"]) is not int or event["version"] != 1
                or event["type"] != json.loads(initial["rule"])["eventType"]):
            raise Rejected("INVALID_DELIVERY")
        # Equivalent signed JSON encodings represent the same event. Do not
        # retain the request body, secrets, source signature or headers.
        digest = sha256(canonical(event).encode()).hexdigest()
        key = "event:" + _token(event["id"])
        with self.store.transaction() as db:
            if self.store.instance(db) != instance:
                raise Rejected("STORE_INSTANCE_CHANGED")
            trigger = read_policy(db)
            if tuple(trigger) != tuple(initial):
                raise Rejected("STALE_GENERATION")
            return self._accept(db,trigger,key,signed_at,None,digest,"verified",now)

    def claim(self, actor, trigger_id, *, now, lease_seconds=30, webhook_bot=None, expected_target=None):
        self._authorize(actor, "claim", trigger_id)
        now, lease_seconds = _timestamp(now), _integer(lease_seconds, 1, 300)
        with self.store.transaction() as db:
            trigger = self._trigger(db, trigger_id)
            self._require_dispatch_target(actor,db,trigger,expected_target)
            if webhook_bot is not None:
                bot_scope = "bot/" + _token(webhook_bot)
                self._authorize(actor, "dispatch", trigger_id)
                self.store._authorize(actor, "wake", bot_scope)
                self.store._authorize(actor, "bot.wake", bot_scope)
                if trigger["kind"] != "webhook" or trigger["target_bot"] != webhook_bot:
                    raise Rejected("WEBHOOK_TARGET_MISMATCH")
            if not trigger["enabled"]:
                return None
            if trigger["kind"] == "webhook":
                db.execute("""UPDATE automation_occurrences SET state='suppressed',suppress_reason='delivery-expired'
                    WHERE trigger_id=? AND generation=? AND state IN ('pending','claimed') AND instant<?""",
                           (trigger_id, trigger["generation"], now - _WEBHOOK_MAX_AGE))
            db.execute("""UPDATE automation_occurrences SET state='suppressed',suppress_reason='retry-limit'
                WHERE trigger_id=? AND state='claimed' AND lease_until<=? AND attempt>=?""",
                       (trigger_id, now, _MAX_ATTEMPTS))
            row = db.execute("""SELECT * FROM automation_occurrences
                WHERE trigger_id=? AND generation=? AND attempt<? AND next_attempt<=?
                AND (state='pending' OR (state='claimed' AND lease_until<=?))
                ORDER BY instant,event_key LIMIT 1""",
                             (trigger_id, trigger["generation"], _MAX_ATTEMPTS, now, now)).fetchone()
            if row is None:
                return None
            token = uuid4().hex
            db.execute("""UPDATE automation_occurrences SET state='claimed',lease_token=?,lease_actor=?,
                lease_issued_at=?,lease_until=?,attempt=attempt+1 WHERE trigger_id=? AND event_key=?""",
                       (token, actor.subject, now, now + lease_seconds, trigger_id, row["event_key"]))
            return Claim(trigger_id, row["event_key"], token, row["generation"], row["wake_id"])

    @contextmanager
    def _claimed(self, actor, claim, now, expected_target, *, waking=False):
        with self.store.transaction() as db:
            trigger = self._trigger(db, claim.trigger_id)
            row = self._select_occurrence(db, claim.trigger_id, claim.event_key)
            if (not row or row["generation"] != claim.generation or row["wake_id"] != claim.wake_id
                or row["lease_token"] != claim.token or row["lease_actor"] != actor.subject):
                raise Rejected("STALE_CLAIM")
            terminal = row["state"] == "woken" or (
                row["state"] == "suppressed" and row["suppress_reason"] in _TERMINAL_WAKE_REASONS)
            if not terminal and (not trigger["enabled"] or trigger["generation"] != claim.generation):
                raise Rejected("STALE_GENERATION")
            self._require_dispatch_target(actor, db, trigger, expected_target)
            if waking:
                self.store._authorize(actor, "wake", "bot/" + trigger["target_bot"])
            if terminal:
                yield db, trigger, row
                return
            if row["state"] != "claimed" or row["lease_until"] is None:
                raise Rejected("STALE_CLAIM")
            if now >= row["lease_until"]:
                # Commit loss of this token before reporting expiry. Keep the
                # deadline so clock rollback cannot allow early re-claim.
                db.execute("""UPDATE automation_occurrences SET lease_token=NULL,
                    lease_actor=NULL,lease_issued_at=NULL WHERE trigger_id=? AND event_key=?""",
                           (claim.trigger_id, claim.event_key))
            else:
                # Legacy claims and reads before issuance have no dispatch authority.
                if row["lease_issued_at"] is None or now < row["lease_issued_at"]:
                    raise Rejected("STALE_CLAIM")
                yield db, trigger, row
                return
        raise Rejected("STALE_CLAIM")

    def _expire_webhook(self, db, trigger, row, claim, now):
        if trigger["kind"] != "webhook" or now - row["instant"] <= _WEBHOOK_MAX_AGE:
            return None
        db.execute("UPDATE automation_occurrences SET state='suppressed',suppress_reason='delivery-expired' "
                   "WHERE trigger_id=? AND event_key=?", (claim.trigger_id, claim.event_key))
        return self._receipt(self._select_occurrence(db, claim.trigger_id, claim.event_key))

    def wake(self, actor, claim, *, now, create_run=None, expected_target=None):
        """Create a wake exactly once. Adapter callback may only use the passed SQLite transaction.

        A downstream asynchronous consumer must deduplicate with wake_id; this
        method never invokes an external runtime, shell, or HTTP endpoint.
        """
        if not isinstance(claim, Claim):
            raise Rejected("VALIDATION")
        self._authorize(actor, "dispatch", claim.trigger_id)
        now = _timestamp(now)
        with self._claimed(actor, claim, now, expected_target, waking=True) as (db, trigger, row):
            if row["state"] in {"woken", "suppressed"}:
                return self._receipt(row)
            expired = self._expire_webhook(db, trigger, row, claim, now)
            if expired is not None:
                return expired
            intent = WakeIntent(claim.wake_id, claim.trigger_id, trigger["target_bot"], claim.event_key,row["target_epoch"])
            # A terminal policy denial still commits the suppression receipt,
            # but must never commit earlier writes made by the wake adapter.
            db.execute("SAVEPOINT automation_wake")
            try:
                run_id = None if create_run is None else _token(create_run(db, intent))
            except Rejected as exc:
                reason = _TERMINAL_WAKE_DENIALS.get(str(exc))
                if reason is None:
                    raise
                db.execute("ROLLBACK TO automation_wake")
                db.execute("RELEASE automation_wake")
                db.execute("UPDATE automation_occurrences SET state='suppressed',suppress_reason=? "
                           "WHERE trigger_id=? AND event_key=?", (reason, claim.trigger_id, claim.event_key))
                return self._receipt(self._select_occurrence(db, claim.trigger_id, claim.event_key))
            db.execute("RELEASE automation_wake")
            db.execute("""UPDATE automation_occurrences SET state='woken',run_id=?
                WHERE trigger_id=? AND event_key=?""", (run_id, claim.trigger_id, claim.event_key))
            return self._receipt(self._select_occurrence(db, claim.trigger_id, claim.event_key))

    def retry(self, actor, claim, *, now, expected_target=None):
        if not isinstance(claim, Claim):
            raise Rejected("VALIDATION")
        self._authorize(actor, "dispatch", claim.trigger_id)
        now = _timestamp(now)
        with self._claimed(actor, claim, now, expected_target) as (db, trigger, row):
            if row["state"] not in {"woken", "suppressed"}:
                expired = self._expire_webhook(db, trigger, row, claim, now)
                if expired is not None:
                    return expired
                exhausted = row["attempt"] >= _MAX_ATTEMPTS
                db.execute("""UPDATE automation_occurrences SET state=?,next_attempt=?,suppress_reason=?,
                    lease_token=NULL,lease_actor=NULL,lease_until=NULL,lease_issued_at=NULL WHERE trigger_id=? AND event_key=?""",
                           ("suppressed" if exhausted else "pending", now + min(60, 2 ** row["attempt"]),
                            "retry-limit" if exhausted else None, claim.trigger_id, claim.event_key))
            return self._receipt(self._select_occurrence(db, claim.trigger_id, claim.event_key))

    def bot_schedules(self, actor, bot, *, now, include_instance=False, expected_instance=None, connection=None):
        """Owner-only schedule summary; do not expose webhooks or secret references."""
        from .bots import Bots

        self.store._authorize(actor, "bot.read", "bot/" + _token(bot))
        now = _timestamp(now)
        with (self.store.read_snapshot() if connection is None else nullcontext(connection)) as db:
            if expected_instance is not None and self.store.instance(db) != expected_instance:
                raise Rejected("STORE_INSTANCE_CHANGED")
            profile = Bots._profile(db, bot)
            if profile["owner"] != actor.subject:
                return []
            tables = {row[0] for row in db.execute("""SELECT name FROM sqlite_master WHERE type='table'
                AND name IN ('automation_triggers','automation_occurrences','automation_sweeps')""")}
            if not tables:
                return []  # A Bot can exist before the scheduler is first enabled.
            if len(tables) != 3:
                raise Rejected("SCHEDULE_STORE_UNAVAILABLE")
            rows = db.execute("""SELECT t.id,t.rule,t.generation,t.enabled,t.cursor,
                  (SELECT COUNT(*) FROM automation_occurrences o
                   WHERE o.trigger_id=t.id AND o.generation=t.generation AND o.state='pending') AS pending,
                  (SELECT COUNT(*) FROM automation_occurrences o
                   WHERE o.trigger_id=t.id AND o.generation=t.generation AND o.state='claimed') AS claimed,
                  (SELECT s.skipped FROM automation_sweeps s WHERE s.trigger_id=t.id
                   ORDER BY s.new_cursor DESC LIMIT 1) AS last_skipped
                  FROM automation_triggers t
                  WHERE t.target_bot=? AND t.owner=? AND t.kind='schedule'
                  ORDER BY t.id LIMIT 30""", (bot,actor.subject)).fetchall()
            # Keep schedule-change cancellations visible after pause/resume,
            # without carrying earlier runtime denials into the current generation.
            recent = {row["id"]: db.execute("""SELECT instant,suppress_reason
                      FROM automation_occurrences
                      WHERE trigger_id=? AND state='suppressed'
                        AND (generation=? OR (generation<? AND suppress_reason='generation-fenced'))
                      ORDER BY instant DESC,event_key DESC LIMIT 3""",
                      (row["id"],row["generation"],row["generation"])).fetchall() for row in rows}
            active_runs = {row["id"]: Bots._active_schedule_runs(db,bot,row["id"]) for row in rows}
            instance = self.store.instance(db) if include_instance else None
        result = []
        for row in rows:
            rule = Daily(**json.loads(row["rule"]))
            future = None
            status = "PAUSED" if not row["enabled"] else "SCHEDULED"
            if row["enabled"]:
                try:
                    tick = preview_schedule(rule,max(now,row["cursor"]),count=1)[0]
                    future = {"instant":tick.instant,"local":tick.local}
                except Rejected:
                    status = "PREVIEW_UNAVAILABLE"
            skipped = json.loads(row["last_skipped"]) if row["last_skipped"] else []
            result.append({"triggerId":row["id"],"generation":row["generation"],"status":status,
                           "timezone":rule.timezone,"missed":rule.missed,"next":future,
                           "catchUpLimit":rule.catch_up_limit,"graceSeconds":rule.grace_seconds,
                           **active_runs[row["id"]], **({"storeInstance":instance} if include_instance else {}),
                           "pendingCount":row["pending"],"claimedCount":row["claimed"],
                           "lastSkipped": {"count":len(skipped),"latestInstants":skipped[-3:]} if skipped else None,
                           "recentSuppressions":[{"instant":item["instant"],
                               "reason":_SCHEDULE_SUPPRESSION_LABELS.get(item["suppress_reason"],"UNVERIFIED")}
                               for item in recent[row["id"]]]})
        return result

    @staticmethod
    def _schedule_plan(actor, bot, epoch, trigger_id, schedule, now, instance):
        ticks = preview_schedule(schedule, now, count=3)
        plan = sha256(canonical(["schedule-preview-v2", instance, actor.subject, bot, epoch, trigger_id, vars(schedule),
                                 [tick.instant for tick in ticks]]).encode()).hexdigest()
        return plan, [{"instant":tick.instant, "local":tick.local,
                       "utc":_datetime(tick.instant).isoformat()} for tick in ticks]

    def plan_bot_schedule(self, actor, bot, trigger_id, schedule, *, now, expected_plan=None):
        """Preview, or explicitly save the exact same next occurrences."""
        from .bots import Bots

        self.store._authorize(actor, "bot.manage", "bot/" + _token(bot))
        _token(trigger_id)
        if expected_plan is not None and (not isinstance(expected_plan, str) or
                                           not re.fullmatch(r"[a-f0-9]{64}", expected_plan)):
            raise Rejected("VALIDATION")
        rule = canonical(vars(schedule))
        saving = expected_plan is not None
        with (self.store.transaction() if saving else self.store.read_snapshot()) as db:
            profile = Bots._profile(db, bot)
            if profile["owner"] != actor.subject:
                raise Rejected("SCOPE_DENIED")
            plan, ticks = self._schedule_plan(actor, bot, profile["epoch"], trigger_id, schedule, now, self.store.instance(db))
            if expected_plan is not None and not hmac.compare_digest(expected_plan, plan):
                raise Rejected("SCHEDULE_PREVIEW_CHANGED")
            has_triggers = saving or db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='automation_triggers'").fetchone()
            exists = db.execute("SELECT * FROM automation_triggers WHERE id=?", (trigger_id,)).fetchone() if has_triggers else None
            if exists is not None:
                if (exists["kind"],exists["owner"],exists["target_bot"],exists["rule"]) != (
                    "schedule",actor.subject,bot,rule
                ):
                    raise Rejected("ALREADY_EXISTS")
                if expected_plan is not None:
                    return {"status":"ALREADY_SAVED","triggerId":trigger_id}
            if expected_plan is not None:
                count = db.execute("""SELECT COUNT(*) FROM automation_triggers
                    WHERE target_bot=? AND owner=? AND kind='schedule'""",(bot,actor.subject)).fetchone()[0]
                if count >= 30:
                    raise Rejected("CAPACITY")
                self._insert_trigger(db,actor,trigger_id,"schedule",rule,bot,now)
                return {"status":"SAVED","triggerId":trigger_id}
        return {"status":"PREVIEW","triggerId":trigger_id,"plan":plan,"ticks":ticks}

    def inspect_due(self, actor, trigger_id, bot, *, now):
        """Preview calendar collection for the exact owned schedule, not dispatch."""
        self._authorize(actor, "read", trigger_id)
        now = _timestamp(now)
        with self.store.read_snapshot() as db:
            row = self._trigger(db, trigger_id)
            self._require_target(db,row,OwnedTarget(actor.subject,bot,"schedule",row["generation"]))
            schedule = Daily(**json.loads(row["rule"]))
            chosen, skipped = (_select_due(schedule,row["cursor"],now) if row["enabled"] else ([],[]))
            return {"mode":"COLLECTION_PREVIEW_ONLY","triggerId":trigger_id,
                    "generation":row["generation"],"cursor":row["cursor"],"asOf":now,
                    "status":"PAUSED" if not row["enabled"] else "DUE" if chosen else "NO_COLLECTION",
                    "missed":schedule.missed,"selected":[{"instant":tick.instant,"local":tick.local} for tick in chosen],
                    "skippedCount":len(skipped),"latestSkipped":skipped[-3:]}

    def trigger_status(self, actor, trigger_id, *, owner_only=False, connection=None):
        self._authorize(actor, "read", trigger_id)
        with (self.store.read_snapshot() if connection is None else nullcontext(connection)) as db:
            row = self._trigger(db, trigger_id)
            if owner_only and row["owner"] != actor.subject:
                raise Rejected("SCOPE_DENIED")
            return {"triggerId":trigger_id,"targetBot":row["target_bot"],"kind":row["kind"],
                    "generation":row["generation"],"enabled":bool(row["enabled"]),"cursor":row["cursor"]}

    def set_enabled(self, actor, trigger_id, enabled, *, now, expected_generation=None):
        self._authorize(actor, "manage", trigger_id)
        return self._set_enabled(actor, trigger_id, enabled, now=now, expected_generation=expected_generation)

    def set_bot_schedule_enabled(self, actor, bot, trigger_id, enabled, *, now, expected_generation, expected_instance=None):
        from .bots import Bots

        self.store._authorize(actor, "bot.manage", "bot/" + _token(bot))
        _token(trigger_id)
        _integer(expected_generation, 1, 2**63-1)
        if expected_instance is not None and (not isinstance(expected_instance,str) or
                                              not re.fullmatch(r"[a-f0-9]{32}",expected_instance)):
            raise Rejected("VALIDATION")

        def check_scope(db, trigger):
            if (trigger["kind"] != "schedule" or trigger["target_bot"] != bot or
                Bots._profile(db, bot)["owner"] != actor.subject):
                raise Rejected("SCOPE_DENIED")
            if expected_instance is not None and self.store.instance(db)!=expected_instance:
                raise Rejected("STORE_INSTANCE_CHANGED")

        try:
            return self._set_enabled(actor, trigger_id, enabled, now=now, expected_generation=expected_generation,
                                     check_scope=check_scope)
        except Rejected as exc:
            if str(exc) == "NOT_FOUND":
                raise Rejected("SCOPE_DENIED") from None
            raise

    def _set_enabled(self, actor, trigger_id, enabled, *, now, expected_generation, check_scope=None):
        now = _timestamp(now)
        if type(enabled) is not bool:
            raise Rejected("VALIDATION")
        if expected_generation is not None:
            _integer(expected_generation, 1, 2**63-1)
        with self.store.transaction() as db:
            trigger = self._trigger(db, trigger_id)
            if trigger["owner"] != actor.subject:
                raise Rejected("SCOPE_DENIED")
            if check_scope is not None:
                check_scope(db, trigger)
            generation = trigger["generation"]
            if expected_generation is not None and generation != expected_generation:
                raise Rejected("STALE_GENERATION")
            if bool(trigger["enabled"]) != enabled:
                generation += 1
                db.execute("UPDATE automation_triggers SET enabled=?,generation=?,cursor=? WHERE id=?",
                           (enabled, generation, max(now, trigger["cursor"]), trigger_id))
                db.execute("""UPDATE automation_occurrences SET state='suppressed',suppress_reason='generation-fenced'
                    WHERE trigger_id=? AND state IN ('pending','claimed')""", (trigger_id,))
                db.execute("INSERT INTO automation_state_changes VALUES (?,?,?,?,?)",
                           (trigger_id, generation, actor.subject, enabled, now))
            return {"triggerId": trigger_id, "generation": generation, "enabled": enabled}

    def fence_restored_triggers(self, actor, active, *, now):
        """Pause copied schedules and event ingress pending explicit resume.

        The caller holds the active Store lock until the copy is published.
        No secrets, external data, or provider credentials are imported.
        """
        self.store._authorize(actor, "checkpoint.restore", "system")
        now = _timestamp(now)
        has_triggers = active.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='automation_triggers'").fetchone()
        with self.store.transaction() as db:
            counts = {"schedule":0,"webhook":0,"local_event":0}
            rows = db.execute("SELECT id,kind,generation,cursor FROM automation_triggers").fetchall()
            for row in rows:
                if row["kind"] not in counts:
                    raise Rejected("AUTOMATION_RECOVERY_UNKNOWN_TRIGGER")
                counts[row["kind"]] += 1
                trigger_id = row["id"]
                current = active.execute("SELECT generation,cursor FROM automation_triggers WHERE id=?",
                                         (trigger_id,)).fetchone() if has_triggers else None
                generation = max(row["generation"], current["generation"] if current else 0) + 1
                if generation >= 2**63:
                    raise Rejected("AUTOMATION_RECOVERY_GENERATION_EXHAUSTED")
                cursor = max(now, row["cursor"], current["cursor"] if current else 0)
                db.execute("UPDATE automation_triggers SET enabled=0,generation=?,cursor=? WHERE id=?",
                           (generation, cursor, trigger_id))
                db.execute("""UPDATE automation_occurrences SET state='suppressed',suppress_reason='restore-fenced',
                              lease_token=NULL,lease_actor=NULL,lease_until=NULL,lease_issued_at=NULL
                              WHERE trigger_id=? AND state IN ('pending','claimed')""", (trigger_id,))
                db.execute("INSERT INTO automation_state_changes VALUES (?,?,?,0,?)",
                           (trigger_id, generation, actor.subject, now))
        return counts

    def skipped_batches(self, actor, trigger_id, *, limit=10):
        self._authorize(actor, "read", trigger_id)
        _integer(limit, 1, 100)
        with self.store.transaction() as db:
            self._trigger(db, trigger_id)
            rows = db.execute("""SELECT old_cursor,new_cursor,policy,skipped FROM automation_sweeps
                WHERE trigger_id=? ORDER BY new_cursor DESC LIMIT ?""", (trigger_id, limit))
            return [{"oldCursor": row["old_cursor"], "newCursor": row["new_cursor"],
                     "policy": row["policy"], "skipped": json.loads(row["skipped"])} for row in rows]

    def occurrence(self, actor, trigger_id, event_key):
        self._authorize(actor, "read", trigger_id)
        with self.store.transaction() as db:
            result = self._select_occurrence(db, trigger_id, event_key)
            if result is None:
                raise Rejected("NOT_FOUND")
            return self._receipt(result)
