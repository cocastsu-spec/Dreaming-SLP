"""Export only a bounded no-account App Server metadata diagnostic."""
import argparse
import json

from dreaming_slp.native_probe import Probe, codex_probe


def inspect(executable, *, version, digest, probe=codex_probe):
    try:
        evidence = probe(executable, expected_version=version, expected_sha=digest, thread_readback=True)
    except (ValueError, OSError):
        evidence = Probe("unavailable", "not_tested")
    if not isinstance(evidence, Probe):
        evidence = Probe("unavailable", "not_tested")

    def safe(value, allowed):
        return value if type(value) is str and value in allowed else "unconfirmed"

    pins = (evidence.executable_pin, evidence.version_pin, evidence.observed_version)
    identity_ok = pins == ("matched", "matched", version)
    empty = evidence.isolated_profile == "empty_verified"
    observed = (identity_ok and empty and evidence.transport == "initialized"
                and evidence.ephemeral_start == "verified" and evidence.ephemeral_readback == "verified"
                and evidence.provider_auth == evidence.native_turn == evidence.cross_account_continuity == "not_tested")
    return {
        "classification": "NATIVE_EPHEMERAL_METADATA_ONLY" if observed else "NATIVE_METADATA_UNCONFIRMED",
        "transport": safe(evidence.transport, {"initialized", "unavailable", "rejected", "timeout", "invalid_transport"}),
        "executablePin": safe(evidence.executable_pin, {"matched", "mismatch", "unconfigured", "unverifiable"}),
        "versionPin": safe(evidence.version_pin, {"matched", "mismatch", "unconfigured", "unverifiable"}),
        "observedVersion": version if identity_ok else None,
        "isolatedProfile": safe(evidence.isolated_profile, {"empty_verified", "account_unconfirmed", "home_unconfirmed", "not_tested"}),
        "ephemeralStart": safe(evidence.ephemeral_start, {"verified", "not_tested", "sandbox_unavailable",
                                                          "rejected", "timeout", "invalid_transport"}),
        "ephemeralMetadataReadback": safe(evidence.ephemeral_readback, {"verified", "not_tested", "rejected",
                                                                        "timeout", "invalid_transport"}),
        "providerAuth": "NOT_TESTED",
        "providerTurn": "NOT_RUN",
        "persistentSessionResume": "NOT_RUN",
        "installedAcceptance": "NOT_RUN",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable")
    parser.add_argument("--version", required=True)
    parser.add_argument("--sha256", required=True)
    option = parser.parse_args()
    result = inspect(option.executable, version=option.version, digest=option.sha256)
    print(json.dumps(result, sort_keys=True))
    return 0 if result["classification"] == "NATIVE_EPHEMERAL_METADATA_ONLY" else 2


if __name__ == "__main__":
    raise SystemExit(main())
