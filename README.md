# Dreaming-SLP

Implementation branch for a local-first SLP extension for Orca, targeting Linux and Windows. Voice is out of scope.

## Portable checks

Install Python 3.12+, then run on Linux or Windows:

    python -m unittest discover -s tests -v

These checks exercise the transactional foundation. They do not certify an installed Orca build, native provider sessions, or remote account migration. See `docs/acceptance.md` for evidence status.

Install Node.js 22+ for the worker contract checks:

    node --test tests-js/orca.test.mjs

The Orca plugin source lives in `orca/`. Use an isolated Orca test profile, not an existing installation of the `slp-control` plugin. Set `DREAMING_SLP_PYTHON` to the absolute Python executable, `DREAMING_SLP_SOURCE` to the source checkout, and `DREAMING_SLP_DATA` to an existing private absolute data directory in the Orca worker environment. This checkpoint exposes creation and inspection of a saved Run objective and a durable Stop request; it does not dispatch native agents. It is **not** a release or a replacement for SLP-Orca 1.3.0.

To stage the plugin into a fresh folder for an isolated test profile:

    python scripts/stage_orca.py --dest path/to/new-plugin-dir --data path/to/existing-private-data

The script emits the environment for the isolated Orca worker, verifies the layout through file digests, and does not install, launch, or overwrite any plugin. The package does not include Python or Orca itself.
