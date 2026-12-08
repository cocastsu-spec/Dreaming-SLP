"""Local composition root for deterministic SLP workflows."""
import asyncio
from pathlib import Path

from .a2a import A2AGateway
from .automation import Automation, OwnedTarget
from .bots import Bots
from .browser import Browser
from .connectors import Connectors
from .dispatch import Dispatcher
from .effects import Effects
from .evaluation import TraceBuffer
from .kernel import Kernel
from .mcp import ToolFabric
from .memory import Memory
from .migration import Migrations
from .plugins import Plugins
from .playwright_adapter import PlaywrightBrowser
from .providers import Leases
from .remote import Remote
from .skills import SkillRegistry
from .store import Rejected, Store


class LocalRuntime:
    def __init__(self, db_path, *, resolve_webhook_secret=None, browser_host=None, retain_mcp_artifacts=False,
                 expected_store_instance=None, supervisor_native_host=None):
        # These are process configuration, never credentials supplied by a view request.
        self._supervisor_native_host = supervisor_native_host
        self.store = Store(db_path,initialize=expected_store_instance is None,
                           expected_instance=expected_store_instance)
        self.a2a = A2AGateway(self.store)
        self.automation = Automation(self.store, secret_resolver=resolve_webhook_secret)
        self.bots = Bots(self.store)
        self.memory = Memory(self.store)
        self.skills = SkillRegistry(self.store)
        self.plugins = Plugins(self.store)
        self.connectors = Connectors(self.store)
        self.effects = Effects(self.store)
        self.telemetry = TraceBuffer()
        self.kernel = Kernel(self.store, telemetry=self.telemetry)
        self.dispatcher = Dispatcher(self.store, telemetry=self.telemetry)
        self.native_registry = self.dispatcher.native
        self.browser = Browser(self.store, Path(db_path).absolute().parent / "browser-profiles")
        self.browser_transport = None if browser_host is None else PlaywrightBrowser(self.browser,browser_host)
        self.remote = Remote(self.store)
        self.mcp = ToolFabric(self.store, retain_large_results=retain_mcp_artifacts)
        self.migrations = Migrations(self.store, telemetry=self.telemetry)
        self.provider_leases = Leases(self.store)

    async def supervisor_overview(self, principal, run, options):
        """Read the assigned Supervisor's view; query a configured adapter only for an exact Task."""
        if (self._supervisor_native_host is None or not isinstance(options,dict) or
                set(options) - {"storeInstance"} != {"taskId"}):
            return self.kernel.supervisor_overview(principal,run,options)
        host_actor, observers = self._supervisor_native_host
        async def observe(target):
            callback = observers.get((target.host,target.adapter))
            if callback is None:
                return None
            return await asyncio.wait_for(callback(target),timeout=8)
        return await self.native_registry.supervisor_activity_async(
            principal,host_actor,run,options["taskId"],observe,
            store_scope={key:options[key] for key in options if key != "taskId"})

    def tick(self, actor, trigger_id, *, now, limit=20, expected_target=None):
        """Collect and drain a bounded number of local occurrences, without provider inference."""
        if type(limit) is not int or not 1 <= limit <= 100:
            raise Rejected("VALIDATION")
        collected = self.automation.collect_due(actor, trigger_id, now=now,expected_target=expected_target)
        receipts = self._drain(actor, trigger_id, now, limit,expected_target=expected_target)
        return {"triggerId":trigger_id,"collected":len(collected["occurrences"]),"receipts":receipts}

    def drain_webhook(self, actor, trigger_id, bot, *, now, limit=20, expected_target=None):
        """Drain an explicit trusted trigger/Bot pair, independently of ingress/ACK."""
        if type(limit) is not int or not 1 <= limit <= 100 or not isinstance(bot, str):
            raise Rejected("VALIDATION")
        return self._drain(actor, trigger_id, now, limit, webhook_bot=bot,expected_target=expected_target)

    def drain_local_events(self, actor, trigger_id, target, *, now, limit=20):
        """Drain only an explicit local subscription and its current target generation."""
        if type(target) is not OwnedTarget or target.kind != "local_event" or type(limit) is not int or not 1 <= limit <= 100:
            raise Rejected("VALIDATION")
        return self._drain(actor,trigger_id,now,limit,expected_target=target)

    def _drain(self, actor, trigger_id, now, limit, *, webhook_bot=None, expected_target=None):
        receipts = []
        for _ in range(limit):
            claim = self.automation.claim(actor, trigger_id, now=now, webhook_bot=webhook_bot,expected_target=expected_target)
            if claim is None:
                break
            receipts.append(self.deliver_wake(actor, claim, now=now,expected_target=expected_target))
        return receipts

    def deliver_wake(self, actor, claim, *, now, expected_target=None):
        """Claim, Bot budget, and Kernel Run reference commit in the same SQLite transaction."""
        def create(db, wake):
            self.store._authorize(actor,"bot.wake","bot/"+wake.target_bot)
            if wake.target_epoch is None:
                raise Rejected("WAKE_TARGET_EPOCH_UNKNOWN")
            if self.bots._profile(db,wake.target_bot)["epoch"]!=wake.target_epoch:
                raise Rejected("WAKE_TARGET_EPOCH_CHANGED")
            return self.bots.wake(actor, wake.target_bot, "automation:" + wake.wake_id,
                                  epoch=wake.target_epoch, now=now, expires=now + 60, connection=db)["runId"]
        return self.automation.wake(actor, claim, now=now, create_run=create,expected_target=expected_target)
