"""Conservative, provider-local account eligibility from explicit observations."""
from dataclasses import dataclass
import math


@dataclass(frozen=True)
class Observation:
    account: str
    provider: str
    models: frozenset[str]
    priority: int
    allowance: int | None
    observed_at: float | None
    authenticated: bool = True
    excluded: bool = False
    refresh_at: int | None = None
    refresh_failed: bool = False


@dataclass(frozen=True)
class Decision:
    account: str | None
    state: str
    reasons: tuple[tuple[str, str], ...]


def select(accounts, *, provider, model, now, maximum_age, reserved=frozenset()):
    if not math.isfinite(now) or not math.isfinite(maximum_age) or maximum_age < 0:
        raise ValueError("invalid clock or observation TTL")
    reasons = []
    selected = None
    state = "WAITING_FOR_ACCOUNT"
    if len({(o.provider, o.account) for o in accounts}) != len(accounts):
        raise ValueError("duplicate account observation")
    for obs in sorted(accounts, key=lambda x: (x.priority, x.account)):
        if obs.provider != provider:
            continue
        if obs.excluded:
            reason = "EXCLUDED"
        elif not obs.authenticated:
            reason = "AUTH_REQUIRED"
        elif model not in obs.models:
            reason = "MODEL_UNAVAILABLE"
        elif obs.account in reserved:
            reason = "LEASE_UNAVAILABLE"
        elif obs.observed_at is None or not math.isfinite(obs.observed_at) or not 0 <= now - obs.observed_at <= maximum_age:
            reason = "OBSERVATION_STALE"
        elif type(obs.allowance) is not int or obs.allowance < 0:
            reason = "ALLOWANCE_UNKNOWN"
        elif obs.refresh_failed or (obs.refresh_at is not None and
                                    (type(obs.refresh_at) is not int or now >= obs.refresh_at)):
            reason = "REFRESH_REQUIRED"
        elif obs.allowance == 0:
            reason = "DEPLETED"
        else:
            reason = "ELIGIBLE"
            if selected is None:
                selected, state = obs.account, "SELECTED"
        reasons.append((obs.account, reason))
    return Decision(selected, state, tuple(reasons))
