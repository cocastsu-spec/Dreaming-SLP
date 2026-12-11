"""Read-only preflight for an isolated copy of a legacy SLP-Orca project."""
import argparse
import json
from pathlib import Path

from dreaming_slp.legacy import inspect_legacy_workspace
from dreaming_slp.store import Rejected


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, required=True,
                        help="quiescent copied workspace, never an active Orca project")
    parser.add_argument("--isolated-copy", action="store_true",
                        help="affirm the workspace is an isolated copy")
    args = parser.parse_args()

    receipt = {"validation": "read_only_preflight", "migration_executed": False}
    if not args.isolated_copy:
        receipt.update(outcome="DENIED", reason="ISOLATED_COPY_REQUIRED")
    elif not args.workspace.is_absolute():
        receipt.update(outcome="DENIED", reason="ABSOLUTE_WORKSPACE_REQUIRED")
    else:
        try:
            observation = inspect_legacy_workspace(args.workspace)
        except Rejected as error:
            receipt.update(outcome="DENIED", reason=str(error))
        except (OSError, RuntimeError, ValueError):
            receipt.update(outcome="DENIED", reason="PREFLIGHT_UNAVAILABLE")
        else:
            # The operator receipt needs counts, not a fingerprint of legacy state.
            observation.pop("sha256")
            receipt.update(observation, outcome="OBSERVED")
    print(json.dumps(receipt, sort_keys=True))
    return 0 if receipt["outcome"] == "OBSERVED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
