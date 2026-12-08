"""Persistent scoped Bot profiles and transactional wakes through the one SLP kernel."""
from contextlib import nullcontext
import hashlib
import json
import re
from secrets import token_hex

from .kernel import Kernel, identifier
from .store import Principal, Rejected, canonical


def _require(actor, action, bot):
    if not isinstance(actor, Principal) or f"bot.{action}@bot/{bot}" not in actor.grants:
        raise Rejected("SCOPE_DENIED")


def _key(value):
    if not isinstance(value, str) or not 0 < len(value) <= 250 or any(ord(c) < 32 for c in value):
        raise Rejected("VALIDATION")
    return value


# Only public lifecycle labels cross the Bot-history boundary, never Run state.
_RUN_LIFECYCLE = """CASE
    WHEN json_type(a.state,'$.completed')='true' AND json_type(a.state,'$.stopped')='false' THEN 'COMPLETED'
    WHEN json_type(a.state,'$.stopped')='true' AND json_type(a.state,'$.completed')='false'
      THEN CASE json_extract(a.state,'$.stopReceipt.status')
        WHEN 'STOPPED' THEN 'STOPPED' WHEN 'STOPPING' THEN 'STOPPING' ELSE 'UNVERIFIED' END
    WHEN json_type(a.state,'$.completed')='false' AND json_type(a.state,'$.stopped')='false' THEN 'OPEN'
    ELSE 'UNVERIFIED' END"""


class Bots:
    def __init__(self, store, *, expected_instance=None, initialize=True):
        self.store = store
        self.kernel = Kernel(store)
        if not initialize:
            return
        with store.transaction() as db:
            self._check_instance(store, db, expected_instance)
            for sql in (
                "CREATE TABLE IF NOT EXISTS bot_profiles (id TEXT PRIMARY KEY, owner TEXT NOT NULL, objective TEXT NOT NULL,"
                " tools TEXT NOT NULL, budget INTEGER NOT NULL, spent INTEGER NOT NULL, enabled INTEGER NOT NULL,"
                " epoch INTEGER NOT NULL, initial_budget INTEGER NOT NULL)",
                "CREATE TABLE IF NOT EXISTS bot_budget_changes (bot TEXT NOT NULL, epoch INTEGER NOT NULL,"
                " actor TEXT NOT NULL, prior INTEGER NOT NULL, current INTEGER NOT NULL, spent INTEGER NOT NULL,"
                " PRIMARY KEY(bot,epoch))",
                "CREATE TABLE IF NOT EXISTS bot_wakes (bot TEXT NOT NULL, event TEXT NOT NULL, input_hash TEXT NOT NULL,"
                " run TEXT NOT NULL UNIQUE, epoch INTEGER NOT NULL, PRIMARY KEY(bot,event))",
                "CREATE TABLE IF NOT EXISTS bot_recovery_fences (bot TEXT, event_hash TEXT,"
                " PRIMARY KEY(bot,event_hash))",
                "CREATE TABLE IF NOT EXISTS bot_wake_causes (run TEXT PRIMARY KEY, parent_run TEXT, sender TEXT,"
                " chain TEXT NOT NULL, payload_ref TEXT)",
                "CREATE TABLE IF NOT EXISTS bot_links (sender TEXT NOT NULL, recipient TEXT NOT NULL,"
                " incarnation TEXT, PRIMARY KEY(sender,recipient))",
                "CREATE TABLE IF NOT EXISTS bot_run_results (run TEXT PRIMARY KEY, bot TEXT NOT NULL, evidence TEXT NOT NULL)",
            ):
                db.execute(sql)
            if "incarnation" not in {row["name"] for row in db.execute("PRAGMA table_info(bot_links)")}:
                # Existing links lack an observable issuance identity; require
                # an explicit owner link action before accepting new handoffs.
                db.execute("ALTER TABLE bot_links ADD COLUMN incarnation TEXT")
            if "initial_budget" not in {row["name"] for row in db.execute("PRAGMA table_info(bot_profiles)")}:
                db.execute("ALTER TABLE bot_profiles ADD COLUMN initial_budget INTEGER")
                db.execute("UPDATE bot_profiles SET initial_budget=budget")

    @staticmethod
    def _profile(db, bot):
        row = db.execute("SELECT * FROM bot_profiles WHERE id=?", (bot,)).fetchone()
        if row is None:
            raise Rejected("NOT_FOUND")
        return row

    @staticmethod
    def _check_instance(store, db, expected_instance):
        actual = store.instance(db)
        if expected_instance is not None and actual != expected_instance:
            raise Rejected("STORE_INSTANCE_CHANGED")
        return actual

    @staticmethod
    def creation_state(store, actor, bot, *, intent=None):
        _require(actor, "manage", bot)
        with store.read_snapshot() as db:
            instance = store.instance(db)
            if intent is None:
                return {"storeInstance": instance}
            table = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='bot_profiles'").fetchone()
            saved = None if not table else db.execute(
                "SELECT owner,objective,tools,initial_budget FROM bot_profiles WHERE id=?", (bot,)).fetchone()
            if saved is not None and tuple(saved) != (actor.subject, intent["objective"], "[]", intent["budget"]):
                raise Rejected("BOT_INTENT_CONFLICT")
            return {"botId":bot,"storeInstance":instance,"status":"PRESENT" if saved is not None else "ABSENT"}

    def create(self, actor, bot, objective, *, tools=(), budget=1, expected_instance=None):
        bot = identifier(bot)
        _require(actor, "manage", bot)
        if not isinstance(objective, str) or not objective.strip() or len(objective) > 4096:
            raise Rejected("VALIDATION")
        if type(budget) is not int or not 0 <= budget <= 10000:
            raise Rejected("VALIDATION")
        allowed = sorted({_key(t) for t in tools})
        tools_json = canonical(allowed)
        with self.store.transaction() as db:
            self._check_instance(self.store, db, expected_instance)
            saved = db.execute("SELECT owner,objective,tools,initial_budget FROM bot_profiles WHERE id=?", (bot,)).fetchone()
            if saved is None:
                db.execute("""INSERT INTO bot_profiles(id,owner,objective,tools,budget,spent,enabled,epoch,initial_budget)
                           VALUES(?,?,?,?,?,0,1,1,?)""",
                           (bot,actor.subject,objective,tools_json,budget,budget))
            elif tuple(saved) != (actor.subject, objective, tools_json, budget):
                raise Rejected("ALREADY_EXISTS")
        # Always the creation receipt; it does not assert the Bot's current state.
        return {"botId": bot, "epoch": 1, "state": "SLEEPING"}

    @staticmethod
    def _run_totals(db, bot):
        counts = dict(db.execute(f"""SELECT {_RUN_LIFECYCLE} AS phase, COUNT(*)
            FROM bot_wakes w LEFT JOIN aggregates a ON a.stream=('run/' || w.run)
            WHERE w.bot=? GROUP BY phase""", (bot,)))
        return {"openRunCount": counts.get("OPEN", 0), "stoppingRunCount": counts.get("STOPPING", 0),
                "unverifiedRunCount": counts.get("UNVERIFIED", 0)}, sum(counts.values())

    @staticmethod
    def _active_schedule_runs(db, bot, trigger):
        # Include prior trigger generations: pausing fences dispatch, not an
        # already committed Run. Match the wake receipt as well as the Run ID.
        rows = db.execute(f"""WITH matched AS (
            SELECT w.run, o.instant, {_RUN_LIFECYCLE} AS phase
            FROM automation_occurrences o JOIN bot_wakes w
                ON w.run=o.run_id AND w.bot=? AND w.event=('automation:' || o.wake_id)
            JOIN aggregates a ON a.stream=('run/' || w.run)
            WHERE o.trigger_id=? AND o.state='woken')
            SELECT run, phase, COUNT(*) OVER () AS total
            FROM matched WHERE phase IN ('OPEN','STOPPING')
            ORDER BY instant DESC,run DESC LIMIT 5""", (bot,trigger)).fetchall()
        return {"activeRunCount":rows[0]["total"] if rows else 0,
                "activeRuns":[{"run":row["run"],"phase":row["phase"]} for row in rows]}

    def set_enabled(self, actor, bot, enabled, *, expected_epoch, expected_instance=None):
        bot = identifier(bot)
        _require(actor, "manage", bot)
        if type(enabled) is not bool or type(expected_epoch) is not int:
            raise Rejected("VALIDATION")
        with self.store.transaction() as db:
            self._check_instance(self.store,db,expected_instance)
            current = self._profile(db, bot)
            if current["owner"] != actor.subject:
                raise Rejected("SCOPE_DENIED")
            if current["epoch"] != expected_epoch:
                raise Rejected("STALE_GENERATION")
            epoch = expected_epoch + int(bool(current["enabled"]) != enabled)
            db.execute("UPDATE bot_profiles SET enabled=?,epoch=? WHERE id=?", (int(enabled), epoch, bot))
            counts, _ = self._run_totals(db, bot)
            return {"botId": bot, "epoch": epoch, "state": "SLEEPING" if enabled else "PAUSED", **counts}

    def set_budget(self, actor, bot, budget, *, expected_epoch, expected_instance=None):
        """Only an explicitly authorized owner may change the lifetime Run limit."""
        bot = identifier(bot)
        _require(actor,"budget",bot)
        if (type(budget) is not int or not 0 <= budget <= 10000 or type(expected_epoch) is not int or
                not 1 <= expected_epoch < 2**63):
            raise Rejected("VALIDATION")
        with self.store.transaction() as db:
            self._check_instance(self.store,db,expected_instance)
            current = self._profile(db,bot)
            if current["owner"]!=actor.subject:
                raise Rejected("SCOPE_DENIED")
            if current["epoch"]!=expected_epoch:
                raise Rejected("STALE_GENERATION")
            epoch = current["epoch"]
            if current["budget"]!=budget:
                if epoch==2**63-1:
                    raise Rejected("BOT_EPOCH_EXHAUSTED")
                epoch += 1
                db.execute("INSERT INTO bot_budget_changes VALUES(?,?,?,?,?,?)",
                           (bot,epoch,actor.subject,current["budget"],budget,current["spent"]))
                db.execute("UPDATE bot_profiles SET budget=?,epoch=? WHERE id=?",(budget,epoch,bot))
            return {"botId":bot,"epoch":epoch,"budget":budget,"consumed":current["spent"],
                    "remaining":max(0,budget-current["spent"])}

    def connect(self, actor, sender, recipient):
        sender, recipient = identifier(sender), identifier(recipient)
        _require(actor, "manage", sender)
        _require(actor, "manage", recipient)
        if sender == recipient:
            raise Rejected("CAUSE_CHAIN_LIMIT")
        with self.store.transaction() as db:
            if any(self._profile(db, who)["owner"] != actor.subject for who in (sender, recipient)):
                raise Rejected("SCOPE_DENIED")
            prior = db.execute("SELECT incarnation FROM bot_links WHERE sender=? AND recipient=?",
                               (sender,recipient)).fetchone()
            if prior is not None and prior["incarnation"] is not None:
                return prior["incarnation"]
            incarnation = token_hex(16)
            db.execute("""INSERT INTO bot_links(sender,recipient,incarnation) VALUES(?,?,?)
                       ON CONFLICT(sender,recipient) DO UPDATE SET incarnation=excluded.incarnation""",
                       (sender,recipient,incarnation))
            return incarnation

    def disconnect(self, actor, sender, recipient, *, expected_incarnation):
        sender, recipient = identifier(sender), identifier(recipient)
        _require(actor, "manage", sender)
        _require(actor, "manage", recipient)
        if not isinstance(expected_incarnation,str) or not re.fullmatch(r"[0-9a-f]{32}",expected_incarnation):
            raise Rejected("VALIDATION")
        with self.store.transaction() as db:
            if any(self._profile(db, who)["owner"] != actor.subject for who in (sender, recipient)):
                raise Rejected("SCOPE_DENIED")
            prior = db.execute("SELECT incarnation FROM bot_links WHERE sender=? AND recipient=?",
                               (sender,recipient)).fetchone()
            if prior is None:
                return False
            if prior["incarnation"] != expected_incarnation:
                raise Rejected("STALE_BOT_LINK")
            db.execute("DELETE FROM bot_links WHERE sender=? AND recipient=?",(sender,recipient))
            return True

    def fence_restored_bots(self, actor, active):
        """Retain current pause/budget/replay safety without importing newer Runs."""
        self.store._authorize(actor, "checkpoint.restore", "system")
        tables = {row[0] for row in active.execute("""SELECT name FROM sqlite_master
            WHERE type='table' AND name IN ('bot_profiles','bot_wakes','bot_recovery_fences')""")}
        with self.store.transaction() as db:
            rows = db.execute("SELECT id,owner,budget,spent,epoch FROM bot_profiles").fetchall()
            for row in rows:
                bot = row["id"]
                live = active.execute("SELECT owner,budget,spent,epoch FROM bot_profiles WHERE id=?",
                                      (bot,)).fetchone() if "bot_profiles" in tables else None
                if live is not None and live["owner"] != row["owner"]:
                    raise Rejected("BOT_RECOVERY_OWNER_CONFLICT")
                epoch = max(row["epoch"], live["epoch"] if live else 0) + 1
                if epoch >= 2**63:
                    raise Rejected("BOT_RECOVERY_EPOCH_EXHAUSTED")
                budget = min(live["budget"],row["budget"]) if live else row["budget"]
                spent = max(live["spent"],row["spent"]) if live else row["spent"]
                db.execute("UPDATE bot_profiles SET enabled=0,epoch=?,budget=?,spent=? WHERE id=?",
                           (epoch,budget,spent,bot))
                if live and "bot_wakes" in tables:
                    old_events = {entry[0] for entry in db.execute("SELECT event FROM bot_wakes WHERE bot=?", (bot,))}
                    db.executemany("INSERT OR IGNORE INTO bot_recovery_fences VALUES (?,?)",
                        ((bot, self._event_hash(bot, entry[0]))
                         for entry in active.execute("SELECT event FROM bot_wakes WHERE bot=?", (bot,))
                         if entry[0] not in old_events))
                if live and "bot_recovery_fences" in tables:
                    db.executemany("INSERT OR IGNORE INTO bot_recovery_fences VALUES (?,?)",
                        ((bot, entry[0]) for entry in active.execute(
                            "SELECT event_hash FROM bot_recovery_fences WHERE bot=?", (bot,))))
            db.execute("DELETE FROM bot_links")
        return len(rows)

    @staticmethod
    def _event_hash(bot, event):
        return hashlib.sha256(canonical([bot,event]).encode()).hexdigest()

    def wake(self, actor, bot, event, *, epoch, now, expires, sender=None, ancestors=None,
             parent_run=None, payload_ref=None, sender_epoch=None, link_incarnation=None, requested_tools=(), connection=None):
        bot, event = identifier(bot), _key(event)
        _require(actor, "wake", bot)
        if type(epoch) is not int or type(now) is not int or type(expires) is not int or not 0 <= now < expires:
            raise Rejected("EXPIRED_OR_INVALID")
        if ancestors is not None and (not isinstance(ancestors, (tuple, list)) or len(ancestors) > 4):
            raise Rejected("CAUSE_CHAIN_LIMIT")
        supplied_chain = None if ancestors is None else [identifier(x) for x in ancestors]
        needs = sorted({_key(t) for t in requested_tools})
        if sender is not None:
            sender = identifier(sender)
            if actor.subject != sender:
                raise Rejected("SCOPE_DENIED")
            _require(actor, "send", sender)
            if parent_run is None or payload_ref is None or sender_epoch is None or link_incarnation is None:
                raise Rejected("MESSAGE_PROVENANCE_REQUIRED")
            if (type(sender_epoch) is not int or not 1 <= sender_epoch < 2**63 or
                    not isinstance(link_incarnation,str) or not re.fullmatch("[0-9a-f]{32}",link_incarnation)):
                raise Rejected("VALIDATION")
            parent_run, payload_ref = identifier(parent_run), identifier(payload_ref)
            self.store._authorize(actor, "read", "run/" + parent_run)
        elif (supplied_chain or parent_run is not None or payload_ref is not None or
              sender_epoch is not None or link_incarnation is not None):
            raise Rejected("SCOPE_DENIED")
        event_hash = self._event_hash(bot, event)
        run = "bot-" + event_hash[:40]
        with (self.store.transaction() if connection is None else nullcontext(connection)) as db:
            profile = self._profile(db, bot)
            chain = []
            if sender is not None:
                source = self._profile(db, sender)
                link = db.execute("SELECT incarnation FROM bot_links WHERE sender=? AND recipient=?",
                                  (sender,bot)).fetchone()
                if not source["enabled"] or link is None:
                    raise Rejected("SCOPE_DENIED")
                if source["epoch"]!=sender_epoch:
                    raise Rejected("STALE_SENDER_GENERATION")
                if link["incarnation"]!=link_incarnation:
                    raise Rejected("STALE_BOT_LINK")
                parent = db.execute("""SELECT c.chain,a.state FROM bot_wakes w
                    JOIN bot_wake_causes c ON c.run=w.run
                    JOIN aggregates a ON a.stream=('run/' || w.run)
                    WHERE w.bot=? AND w.run=?""", (sender,parent_run)).fetchone()
                if not parent or json.loads(parent["state"]).get("stopped"):
                    raise Rejected("MESSAGE_PARENT_UNAVAILABLE")
                chain = json.loads(parent["chain"])
                if not chain or chain[-1] != sender or len(chain) > 4 or bot in chain or len(set(chain)) != len(chain):
                    raise Rejected("CAUSE_CHAIN_LIMIT")
                if supplied_chain is not None and supplied_chain != chain:
                    raise Rejected("CAUSE_CHAIN_MISMATCH")
            packet = {"epoch": epoch, "sender": sender, "chain": chain, "tools": needs, "expires": expires}
            if sender is not None:
                packet.update(parent=parent_run, payloadRef=payload_ref, senderEpoch=sender_epoch,
                              linkIncarnation=link_incarnation)
            input_hash = hashlib.sha256(canonical(packet).encode()).hexdigest()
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
            if db.execute("SELECT 1 FROM bot_recovery_fences WHERE bot=? AND event_hash=?", (bot,event_hash)).fetchone():
                raise Rejected("RECOVERY_EVENT_FENCED")
            if profile["spent"] >= profile["budget"]:
                raise Rejected("BUDGET_EXHAUSTED")
            principal = Principal("system-bot-" + run[4:], frozenset({"CreateRun@run/" + run}))
            self.kernel.command(principal, run, "CreateRun", {
                "version": 0, "generation": 1, "key": run, "payload": {
                    "lead": "lead-" + run, "supervisor": "supervisor-" + run, "objective": profile["objective"]
                }
            }, connection=db)
            db.execute("INSERT INTO bot_wakes VALUES(?,?,?,?,?)", (bot, event, input_hash, run, epoch))
            db.execute("INSERT INTO bot_wake_causes VALUES(?,?,?,?,?)", (run, parent_run, sender, canonical([*chain, bot]), payload_ref))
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
            if not aggregate:
                raise Rejected("RUN_NOT_COMPLETED")
            state = json.loads(aggregate["state"])
            if state.get("completed") is not True or state.get("stopped") is not False:
                raise Rejected("RUN_NOT_COMPLETED")
            proof = state.get("verification") or {}
            if (proof.get("candidate")!=self.kernel._accepted_digest(state) or
                    set(proof.get("checks",{}))!=set(state.get("requiredGates",["integration"])) or
                    not proof.get("checks") or any(value is not True for value in proof["checks"].values()) or
                    proof.get("evidence")!=refs):
                raise Rejected("BOT_EVIDENCE_MISMATCH")
            prior = db.execute("SELECT bot,evidence FROM bot_run_results WHERE run=?", (run,)).fetchone()
            if prior is not None and tuple(prior) != (bot,canonical(refs)):
                raise Rejected("IDEMPOTENCY_CONFLICT")
            db.execute("INSERT OR IGNORE INTO bot_run_results VALUES(?,?,?)", (run, bot, canonical(refs)))

    @staticmethod
    def run_overview(store, actor, bot, run, *, expected_instance=None):
        """Read one owner-bound wake without exposing the private Run snapshot."""
        bot, run = identifier(bot), identifier(run)
        _require(actor, "read", bot)
        with store.read_snapshot() as db:
            profile = db.execute("SELECT owner FROM bot_profiles WHERE id=?", (bot,)).fetchone()
            if profile is None or actor.subject != profile["owner"]:
                raise Rejected("SCOPE_DENIED")
            if expected_instance is not None and store.instance(db) != expected_instance:
                raise Rejected("STORE_INSTANCE_CHANGED")
            record = db.execute(f"""SELECT w.epoch,a.state,a.version,r.evidence,
                                      {_RUN_LIFECYCLE} AS phase
                FROM bot_wakes w LEFT JOIN aggregates a ON a.stream=('run/' || w.run)
                LEFT JOIN bot_run_results r ON r.run=w.run AND r.bot=w.bot
                WHERE w.bot=? AND w.run=?""", (bot,run)).fetchone()
            if record is None:
                raise Rejected("SCOPE_DENIED")
            state = json.loads(record["state"]) if record["state"] else {}
            tasks = state.get("tasks")
            if record["phase"] == "UNVERIFIED" or not isinstance(tasks,dict):
                return {"botId":bot,"run":run,"wakeEpoch":record["epoch"],"phase":"UNVERIFIED",
                        "sequence":None,"taskCount":None,"acceptedTaskCount":None,"evidenceRecorded":False}
            refs = (state.get("verification") or {}).get("evidence")
            recorded = (record["phase"] == "COMPLETED" and isinstance(refs,list) and bool(refs) and
                        record["evidence"] == canonical(refs))
            return {"botId":bot,"run":run,"wakeEpoch":record["epoch"],"phase":record["phase"],
                    "sequence":record["version"],"taskCount":len(tasks),
                    "acceptedTaskCount":sum(isinstance(task,dict) and task.get("status") == "ACCEPTED"
                                            for task in tasks.values()),
                    "evidenceRecorded":recorded}

    def history(self, actor, bot, *, panel_summary=False, before=None, expected_instance=None, connection=None):
        bot = identifier(bot)
        _require(actor, "read", bot)
        with (self.store.read_snapshot() if connection is None else nullcontext(connection)) as db:
            profile = self._profile(db, bot)
            if panel_summary:
                instance = self.store.instance(db)
                if expected_instance is not None and instance != expected_instance:
                    raise Rejected("STORE_INSTANCE_CHANGED")
                cursor = None
                if before is not None:
                    cursor = db.execute("SELECT rowid FROM bot_wakes WHERE bot=? AND run=?",
                                        (bot, identifier(before))).fetchone()
                    if cursor is None:
                        raise Rejected("HISTORY_CURSOR_NOT_FOUND")
                rows = db.execute(f"""SELECT w.run,w.epoch,w.event,c.run AS known,c.parent_run,
                                  {_RUN_LIFECYCLE} AS phase FROM bot_wakes w
                           LEFT JOIN bot_wake_causes c ON c.run=w.run
                           LEFT JOIN aggregates a ON a.stream=('run/' || w.run)
                           WHERE w.bot=? AND (? IS NULL OR w.rowid<?) ORDER BY w.rowid DESC LIMIT 41""",
                                  (bot, cursor[0] if cursor else None, cursor[0] if cursor else None)).fetchall()
                next_before = rows[39]["run"] if len(rows) > 40 else None
                rows = rows[:40]
            else:
                if before is not None:
                    raise Rejected("VALIDATION")
                rows = db.execute("""SELECT w.run,w.epoch,w.event,r.evidence,c.run AS known,c.parent_run
                           FROM bot_wakes w LEFT JOIN bot_run_results r ON r.run=w.run AND r.bot=w.bot
                           LEFT JOIN bot_wake_causes c ON c.run=w.run WHERE w.bot=? ORDER BY w.rowid""", (bot,)).fetchall()
            counts, total = self._run_totals(db, bot) if panel_summary else ({}, len(rows))
            tables = {row[0] for row in db.execute("""SELECT name FROM sqlite_master WHERE type='table'
                AND name IN ('automation_occurrences','automation_triggers')""")}
            automated = {}
            if len(tables) == 2:
                automated = dict(db.execute("""SELECT w.run,
                    CASE WHEN COUNT(*)=1 THEN MIN(t.kind) ELSE 'unknown' END
                    FROM bot_wakes w JOIN automation_occurrences o
                        ON o.run_id=w.run AND w.event=('automation:' || o.wake_id)
                    JOIN automation_triggers t ON t.id=o.trigger_id AND t.target_bot=w.bot
                    WHERE w.bot=? AND o.state='woken' AND t.kind IN ('schedule','webhook','local_event')
                    GROUP BY w.run""", (bot,)))
            history = []
            for row in reversed(rows) if panel_summary else rows:
                origin = (automated[row["run"]] if row["run"] in automated else
                          "unknown" if re.fullmatch(r"automation:[0-9a-f]{64}",row["event"]) else
                          "handoff" if row["parent_run"] else "local" if row["known"] else "unknown")
                item = {"run":row["run"], "epoch":row["epoch"], "wakeOrigin":origin}
                if panel_summary:
                    item["phase"] = row["phase"]
                else:
                    if "read@run/" + row["run"] in actor.grants:
                        item["evidence"] = json.loads(row["evidence"]) if row["evidence"] else []
                    if row["parent_run"] and "read@run/" + row["parent_run"] in actor.grants:
                        item["parentRun"] = row["parent_run"]
                history.append(item)
            result = {"botId": bot, "epoch": profile["epoch"], "enabled": bool(profile["enabled"]),
                    "consumed": profile["spent"], "budget": profile["budget"],
                    "remaining": max(0, profile["budget"] - profile["spent"]),
                    "runCount": total, "runs":history}
            if panel_summary:
                result.update(counts, nextBefore=next_before, storeInstance=instance)
            return result
