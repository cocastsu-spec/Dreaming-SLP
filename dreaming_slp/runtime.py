"""Local composition root for deterministic SLP workflows."""
from .automation import Automation
from .bots import Bots
from .memory import Memory
from .plugins import Plugins
from .skills import SkillRegistry
from .store import Store


class LocalRuntime:
    def __init__(self, db_path, *, resolve_webhook_secret=None):
        self.store = Store(db_path)
        self.automation = Automation(self.store, secret_resolver=resolve_webhook_secret)
        self.bots = Bots(self.store)
        self.memory = Memory(self.store)
        self.skills = SkillRegistry(self.store)
        self.plugins = Plugins(self.store)

    def deliver_wake(self, actor, claim, *, now):
        """Claim, Bot budget, and Kernel Run reference commit in the same SQLite transaction."""
        def create(db, wake):
            bot = self.bots._profile(db, wake.target_bot)
            expected_epoch = bot["epoch"]
            return self.bots.wake(actor, wake.target_bot, "automation:" + wake.wake_id,
                                  epoch=expected_epoch, now=now, expires=now + 60, connection=db)["runId"]
        return self.automation.wake(actor, claim, now=now, create_run=create)
