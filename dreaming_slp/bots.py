"""Persistent scoped Bot profiles and transactional wakes through the one SLP kernel."""
from contextlib import nullcontext
import hashlib
import json

from .kernel import Kernel, identifier
from .store import Principal, Rejected, canonical


def _require(actor, action, bot):
    if not isinstance(actor, Principal) or f"bot.{action}@bot/{bot}" not in actor.grants:
        raise Rejected("SCOPE_DENIED")


def _key(value):
    if not isinstance(value, str) or not 0 < len(value) <= 250 or any(ord(c) < 32 for c in value):
        raise Rejected("VALIDATION")
    return value


class Bots:
    def __init__(self, store):
        self.store = store
        self.kernel = Kernel(store)
        with store.transaction() as db:
            for sql in (
                "CREATE TABLE IF NOT EXISTS bot_profiles (id TEXT PRIMARY KEY, owner TEXT NOT NULL, objective TEXT NOT NULL,"
                " tools TEXT NOT NULL, budget INTEGER NOT NULL, spent INTEGER NOT NULL, enabled INTEGER NOT NULL, epoch INTEGER NOT NULL)",
                "CREATE TABLE IF NOT EXISTS bot_wakes (bot TEXT NOT NULL, event TEXT NOT NULL, input_hash TEXT NOT NULL,"
                " run TEXT NOT NULL UNIQUE, epoch INTEGER NOT NULL, PRIMARY KEY(bot,event))",
                "CREATE TABLE IF NOT EXISTS bot_links (sender TEXT NOT NULL, recipient TEXT NOT NULL, PRIMARY KEY(sender,recipient))",
                "CREATE TABLE IF NOT EXISTS bot_run_results (run TEXT PRIMARY KEY, bot TEXT NOT NULL, evidence TEXT NOT NULL)",
            ):
                db.execute(sql)

    @staticmethod
    def _profile(db, bot):
        row = db.execute("SELECT * FROM bot_profiles WHERE id=?", (bot,)).fetchone()
        if row is None:
            raise Rejected("NOT_FOUND")
        return row

    def create(self, actor, bot, objective, *, tools=(), budget=1):
        bot = identifier(bot)
        _require(actor, "manage", bot)
        if not isinstance(objective, str) or not objective.strip() or len(objective) > 4096:
            raise Rejected("VALIDATION")
        if type(budget) is not int or not 0 <= budget <= 10000:
            raise Rejected("VALIDATION")
        allowed = sorted({_key(t) for t in tools})
        tools_json = canonical(allowed)
        with self.store.transaction() as db:
            saved = db.execute("SELECT owner,objective,tools,budget FROM bot_profiles WHERE id=?", (bot,)).fetchone()
            if saved is None:
                db.execute("INSERT INTO bot_profiles VALUES(?,?,?,?,?,0,1,1)",
                           (bot, actor.subject, objective, tools_json, budget))
            elif tuple(saved) != (actor.subject, objective, tools_json, budget):
                raise Rejected("ALREADY_EXISTS")
        # Always the creation receipt; it does not assert the Bot's current state.
        return {"botId": bot, "epoch": 1, "state": "SLEEPING"}

    def set_enabled(self, actor, bot, enabled, *, expected_epoch):
        bot = identifier(bot)
        _require(actor, "manage", bot)
        if type(enabled) is not bool or type(expected_epoch) is not int:
            raise Rejected("VALIDATION")
        with self.store.transaction() as db:
            current = self._profile(db, bot)
            if current["owner"] != actor.subject:
                raise Rejected("SCOPE_DENIED")
            if current["epoch"] != expected_epoch:
                raise Rejected("STALE_GENERATION")
            epoch = expected_epoch + int(bool(current["enabled"]) != enabled)
            db.execute("UPDATE bot_profiles SET enabled=?,epoch=? WHERE id=?", (int(enabled), epoch, bot))
            return {"botId": bot, "epoch": epoch, "state": "SLEEPING" if enabled else "PAUSED"}

    def connect(self, actor, sender, recipient):
        sender, recipient = identifier(sender), identifier(recipient)
        _require(actor, "manage", sender)
        _require(actor, "manage", recipient)
        if sender == recipient:
            raise Rejected("CAUSE_CHAIN_LIMIT")
        with self.store.transaction() as db:
            if any(self._profile(db, who)["owner"] != actor.subject for who in (sender, recipient)):
                raise Rejected("SCOPE_DENIED")
            db.execute("INSERT OR IGNORE INTO bot_links VALUES(?,?)", (sender, recipient))

    def wake(self, actor, bot, event, *, epoch, now, expires, sender=None, ancestors=(), requested_tools=(), connection=None):
        bot, event = identifier(bot), _key(event)
        _require(actor, "wake", bot)
        if type(epoch) is not int or type(now) is not int or type(expires) is not int or not 0 <= now < expires:
            raise Rejected("EXPIRED_OR_INVALID")
        if not isinstance(ancestors, (tuple, list)) or len(ancestors) > 4:
            raise Rejected("CAUSE_CHAIN_LIMIT")
        chain = [identifier(x) for x in ancestors]
        if bot in chain or len(set(chain)) != len(chain):
            raise Rejected("CAUSE_CHAIN_LIMIT")
        needs = sorted({_key(t) for t in requested_tools})
        if sender is not None:
            sender = identifier(sender)
            if actor.subject != sender or not chain or chain[-1] != sender:
                raise Rejected("SCOPE_DENIED")
            _require(actor, "send", sender)
        elif chain:
            raise Rejected("SCOPE_DENIED")
        packet = {"epoch": epoch, "sender": sender, "chain": chain, "tools": needs, "expires": expires}
        input_hash = hashlib.sha256(canonical(packet).encode()).hexdigest()
        run = "bot-" + hashlib.sha256(canonical([bot, event]).encode()).hexdigest()[:40]
        with (self.store.transaction() if connection is None else nullcontext(connection)) as db:
            profile = self._profile(db, bot)
            if sender is not None:
                if not self._profile(db, sender)["enabled"] or not db.execute(
                    "SELECT 1 FROM bot_links WHERE sender=? AND recipient=?", (sender, bot)
                ).fetchone():
                    raise Rejected("SCOPE_DENIED")
            if not set(needs) <= set(json.loads(profile["tools"])):
                raise Rejected("POLICY_DENIED")
            seen = db.execute("SELECT * FROM bot_wakes WHERE bot=? AND event=?", (bot, event)).fetchone()
            if seen:
                if seen["input_hash"] != input_hash:
                    raise Rejected("IDEMPOTENCY_CONFLICT")
                return {"botId": bot, "runId": seen["run"], "epoch": seen["epoch"]}
            if not profile["enabled"]:
                raise Rejected("BOT_PAUSED")
            if profile["epoch"] != epoch:
                raise Rejected("STALE_GENERATION")
            if profile["spent"] >= profile["budget"]:
                raise Rejected("BUDGET_EXHAUSTED")
            principal = Principal("system-bot-" + run[4:], frozenset({"CreateRun@run/" + run}))
            self.kernel.command(principal, run, "CreateRun", {
                "version": 0, "generation": 1, "key": run, "payload": {
                    "lead": "lead-" + run, "supervisor": "supervisor-" + run, "objective": profile["objective"]
                }
            }, connection=db)
            db.execute("INSERT INTO bot_wakes VALUES(?,?,?,?,?)", (bot, event, input_hash, run, epoch))
            db.execute("UPDATE bot_profiles SET spent=spent+1 WHERE id=?", (bot,))
            return {"botId": bot, "runId": run, "epoch": epoch}

    def record_result(self, actor, bot, run, evidence):
        bot, run = identifier(bot), identifier(run)
        _require(actor, "record", bot)
        self.store._authorize(actor, "read", "run/" + run)
        if not isinstance(evidence, (list, tuple)) or not evidence:
            raise Rejected("INSUFFICIENT_EVIDENCE")
        refs = [identifier(x) for x in evidence]
        with self.store.transaction() as db:
            known = db.execute("SELECT 1 FROM bot_wakes WHERE bot=? AND run=?", (bot, run)).fetchone()
            if not known:
                raise Rejected("NOT_FOUND")
            aggregate = db.execute("SELECT state FROM aggregates WHERE stream=?", ("run/"+run,)).fetchone()
            if not aggregate or not json.loads(aggregate["state"]).get("completed"):
                raise Rejected("RUN_NOT_COMPLETED")
            prior = db.execute("SELECT evidence FROM bot_run_results WHERE run=?", (run,)).fetchone()
            if prior is not None and prior["evidence"] != canonical(refs):
                raise Rejected("IDEMPOTENCY_CONFLICT")
            db.execute("INSERT OR IGNORE INTO bot_run_results VALUES(?,?,?)", (run, bot, canonical(refs)))

    def history(self, actor, bot):
        bot = identifier(bot)
        _require(actor, "read", bot)
        with self.store.transaction() as db:
            profile = self._profile(db, bot)
            result = db.execute("SELECT w.run,w.epoch,r.evidence FROM bot_wakes w LEFT JOIN bot_run_results r ON r.run=w.run"
                                " WHERE w.bot=? ORDER BY w.rowid", (bot,))
            return {"botId": bot, "epoch": profile["epoch"], "enabled": bool(profile["enabled"]), "consumed": profile["spent"],
                    "runs": [{"run": row["run"], "epoch": row["epoch"],
                              "evidence": json.loads(row["evidence"]) if row["evidence"] else []} for row in result]}
