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

## Verify a checkpoint without certifying an installation

From a clean checkout, run `python scripts/record_fixture_evidence.py` and pass its JSON to `python scripts/export_acceptance.py --fixtures-stdin`. The result binds the observations to the full commit and execution OS; the 89 product verdicts remain separate. Linux staging and component preview are not Windows/Orca Desktop acceptance. See `docs/checkpoint.md`, `docs/windows-acceptance.md` and `docs/dependency-boundaries.md`.

Use `moduleReadiness` for the 14 module-level summaries. It separates the 71 module rows from the other 18 product gates and does not count fixture results as installed modules. A row can have both a passing and a failing fixture of different kinds.

An isolated host can perform one bounded pass over explicitly selected local schedules: `python scripts/run_local_schedule.py --data "<absolute isolated data directory>" tick-many --target <schedule-id> <bot-id> --target <another-schedule-id> <another-bot-id>`. Use up to 20 distinct schedules. A failing target is reported independently and the command exits nonzero after checking the other targets. If the local database is restored during a sweep, the command stops rather than continuing in the replacement. This runs once, creates only durable local Run records for due occurrences, and does not start providers or install a background service.

To enable the optional credential-free Codex diagnostic in a test profile, set `DREAMING_SLP_CODEX` to an absolute, trusted Codex CLI path in the worker environment. The probe uses a fresh local profile and does not log in or run inference.

For a Linux/Windows comparison, export fixture evidence on each host from the same clean commit. Pass a JSON array containing those one or two export objects to `python -m scripts.compare_fixture_platforms` on that commit. The comparison distinguishes missing observations, differences, and matched fixture results. It checks the committed matrix and report consistency, but does not authenticate a host or certify the installed application.
