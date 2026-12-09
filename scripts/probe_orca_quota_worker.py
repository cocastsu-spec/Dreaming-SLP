"""Exercise the two quota-policy cases against Orca's real disposable dev worker."""
from functools import partial
from pathlib import Path
import sqlite3

from dreaming_slp.cockpit import QuotaCache, QuotaReceipt, QuotaWindow
from dreaming_slp.store import Principal, Rejected, Store, canonical
from .probe_orca_dev_worker import inspect_worker
from .probe_orca_run_snapshot import _result

PASS = "LOCAL_DEV_QUOTA_POLICY_PREVIEWS_OBSERVED"
WINDOWS_PASS = "WINDOWS_DEV_QUOTA_POLICY_PREVIEWS_OBSERVED"
METHOD = "dreaming.quotaPolicyPreview"
ALIAS = "fixture-stale-quota"
ACCOUNT = "fixture-only-account"
AT = 1700000000
CASES = (("supported-fixture-model", "OBSERVATION_STALE"),
         ("unsupported-fixture-model", "MODEL_UNAVAILABLE"))


def _quota_state(store):
    with store.read_snapshot() as db:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if tables & {"provider_leases", "provider_moves"}:
            raise ValueError("The read-only fixture must not reserve an account")
        return [tuple(row) for row in db.execute("SELECT * FROM cockpit_quota_view ORDER BY viewer,alias")]


def _observe(call, _directory, _temp, _env, _repository, *, store, policy, original, python=None):
    try:
        baseline = _quota_state(store)
        if len(baseline) != 1:
            return "QUOTA_BASELINE_UNCONFIRMED"
        for index, (model, reason) in enumerate(CASES):
            result = _result(call(METHOD, {"model": model}), METHOD)
            if not isinstance(result, dict):
                return "QUOTA_WORKER_RESPONSE_UNCONFIRMED"
            when = result.get("evaluatedAt")
            expected = {"status": "PREVIEW", "model": model, "state": "WAITING_FOR_ACCOUNT",
                        "mode": "CACHE_PREVIEW_ONLY", "nativeAuth": "NOT_TESTED", "migration": "NOT_RUN",
                        "selectedAlias": None, "leaseEvaluation": "NO_LEASE_LEDGER", "evaluatedAt": when,
                        "reasons": [{"alias": ALIAS, "reason": reason, "observedAt": AT, "cachedThrough": None}]}
            if type(when) is not int or when <= AT + 120 or result != expected:
                return ("QUOTA_STALE_PREVIEW_UNCONFIRMED" if not index
                        else "QUOTA_UNSUPPORTED_PREVIEW_UNCONFIRMED")
            if _quota_state(store) != baseline or policy.read_bytes() != original:
                return "QUOTA_FIXTURE_CHANGED"
        return PASS
    except (OSError, Rejected, sqlite3.Error, TypeError, ValueError):
        return "QUOTA_WORKER_RESPONSE_UNCONFIRMED"


def inspect_quota_worker(cli, env, temp, *, windows=False):
    profile = temp / "primary" / "profile"
    try:
        if env.get("ORCA_USER_DATA_PATH") != str(profile) or profile.resolve(strict=True) != profile:
            return "QUOTA_PROFILE_UNCONFIRMED"
        data = profile / "dreaming-slp-runtime-v1"
        data.mkdir(mode=0o700)
        policy = data / "quota-policy.json"
        original = canonical([{"alias": ALIAS, "accountId": ACCOUNT, "models": [CASES[0][0]],
                               "priority": 0, "authenticated": True, "excluded": False}]).encode("utf-8")
        with policy.open("xb") as handle:
            handle.write(original)
        store = Store(data / "dreaming-slp.sqlite")
        writer = Principal("fixture", frozenset({"quota.write@quota/human"}))
        QuotaCache(store).record(writer, "human", QuotaReceipt(ALIAS, "available", observed_at=AT,
            windows=(QuotaWindow("hourly", 17, None),), _account_id=ACCOUNT), now=AT + 1, started_ns=1)
    except (OSError, Rejected, sqlite3.Error):
        return "QUOTA_FIXTURE_SETUP_FAILED"
    if windows:
        from .probe_orca_windows_worker import inspect_windows_worker
        worker = inspect_windows_worker
    else:
        worker = inspect_worker
    result = worker(cli, env, temp, configured=True,
                    observer=partial(_observe, store=store, policy=policy, original=original))
    return WINDOWS_PASS if windows and result == PASS else result
