# Dreaming-SLP

Implementation branch for a local-first SLP extension for Orca, targeting Linux and Windows. Voice is out of scope.

## Portable checks

Install Python 3.12+, then run on Linux or Windows:

    python -m unittest discover -s tests -v

These checks exercise the transactional foundation. They do not certify an installed Orca build, native provider sessions, or remote account migration. See `docs/acceptance.md` for evidence status.

Install Node.js 22+ for the worker contract checks:

    node --test tests-js/orca.test.mjs

The Orca plugin source lives in `orca/`. Stage it before loading it into a separate Orca test profile. On first run, use the panel’s Python setup, or in the plugin’s settings set **Local Python executable** to the absolute path to a trusted Python 3.12+ interpreter. Restart the test profile so the worker loads that setting. It uses the Python sources bundled beside the worker and keeps its database in `dreaming-slp-runtime-v1` inside the host's current Orca profile. A missing setting or ambiguous profile leaves the backend unconfigured. This checkpoint exposes creation and inspection of a saved Run objective and a durable Stop request; it does not dispatch native agents. It is **not** a release or a replacement for SLP-Orca 1.3.0.

To stage the plugin into a fresh folder for an isolated test profile:

    python scripts/stage_orca.py --dest path/to/new-plugin-dir --data path/to/existing-private-data

The script emits configuration for explicit fixture hosts and writes package file digests. It does not install, launch, or overwrite any plugin. Installed Orca uses the settings above, not that fixture environment. The package does not include Python or Orca itself.

To hand a reviewer a reproducible preview, archive the verified staged folder:

    python -m scripts.export_orca_preview --stage "<absolute staged folder>" --output "<absolute new preview.zip>"

The ZIP contains only the allowlisted plugin package and its checksum manifest, not the private data folder. The command reports both SHA-256 values, never replaces an existing ZIP, and requires a local filesystem that supports hard links (for example, NTFS). This is a preview, not an installer, release, or acceptance receipt.

Before extracting a preview sent by someone else, independently obtain its expected ZIP SHA-256, then verify the archive without executing or extracting anything:

    python -m scripts.verify_orca_preview --zip "<absolute preview.zip>" --expected-sha256 "<trusted ZIP SHA-256>"

This also checks the package's allowed files, per-file checksums, and default plugin permissions. It does not sign the ZIP or verify an installation.

Optional: set **Local Runbox repository** to a trusted local Git checkout outside the Orca profile and restart the worker. Each configured repository gets a separate allocation directory inside the current profile. The configuration alone does not run Git, allocate worktrees, or run an agent. The Runbox check can inspect the selected repository; File Changes still requires a matching Run/Task allocation. This is worktree separation, not OS process isolation.

For an optional account-policy preview, put a local `quota-policy.json` in this profile’s `dreaming-slp-runtime-v1` directory and restart the worker. It is an array of records with `alias`, `accountId`, `models`, `priority`, `authenticated` and `excluded`. Treat it as private configuration. Do not put tokens or passwords in it. The preview explains existing cached observations; it does not sign in, refresh quota, reserve accounts or switch sessions.

### Optional: read Bot memory in Orca

Bot memory reads are off unless the local owner selects sources. In the current private Orca profile, find `dreaming-slp-runtime-v1` and save a regular UTF-8 file named `bot-memory-read-sources.json` there. Use actual Bot and source IDs already registered in that Bot's memory scope, not display names. For example, for the fictional Bot `review-bot` and two existing sources:

```json
[
  ["review-bot", ["project-notes", "review-notes"]]
]
```

Each entry is a pair: one Bot ID, then the list of source IDs it can read. Don't duplicate Bot entries or source IDs, and don't put notes, credentials, or file paths in this policy. Keep it out of source control. This file limits reads; it cannot register a source, override ownership, or grant correction or deletion. To stop future reads, remove the Bot or source from the policy, or delete the policy file; the next read checks it again without a worker restart. Close any already displayed note if you no longer want it on screen.

### Optional: inspect a Task's pinned skills in Orca

Skill inspection is off by default. In the current private Orca profile's `dreaming-slp-runtime-v1` directory, put a regular UTF-8 file named `run-skill-inspection.json`. Each entry pairs an existing Run ID with its skill registry scope ID. Use IDs, not display names or paths. For example:

```json
[
  ["review-run", "review-registry"]
]
```

Use one entry per Run, up to 64 entries and 8 KiB total. Keep this file out of source control and do not put credentials or skill contents in it. Remove the Run entry (or delete the file) to disable its next inspection without restarting the worker.

For a Task with required skills, choose **Xem phiên bản skill của Task** to see its pinned versions. **Kiểm tra package** checks the pinned package and its dependencies against the recorded digest. This opt-in does not register skills, grant writes, or load skills into a provider. A matching digest is not evidence that a provider loaded the skill.

## Verify a checkpoint without certifying an installation

From a clean checkout, run `python scripts/record_fixture_evidence.py` and pass its JSON to `python scripts/export_acceptance.py --fixtures-stdin`. The result binds the observations to the full commit and execution OS; the 89 product verdicts remain separate. Linux staging and component preview are not Windows/Orca Desktop acceptance. See `docs/checkpoint.md`, `docs/windows-acceptance.md` and `docs/dependency-boundaries.md`.

Use `moduleReadiness` for the 14 module-level summaries. It separates the 71 module rows from the other 18 product gates and does not count fixture results as installed modules. A row can have both a passing and a failing fixture of different kinds.

An isolated host can perform one bounded pass over explicitly selected local schedules: `python scripts/run_local_schedule.py --data "<absolute isolated data directory>" tick-many --target <schedule-id> <bot-id> --target <another-schedule-id> <another-bot-id>`. Use up to 20 distinct schedules. A failing target is reported independently and the command exits nonzero after checking the other targets. If the local database is restored during a sweep, the command stops rather than continuing in the replacement. This runs once, creates only durable local Run records for due occurrences, and does not start providers or install a background service.

Before a sweep, the packaged scheduler can show the calendar occurrences it
would collect under the current skip, coalesce or catch-up rule:
`python scripts/run_local_schedule.py --data "<isolated data>" --trigger "<schedule>" --bot "<bot>" due`.
`due` and `status` only read the existing store. The preview does not advance the
cursor, reserve budget, create a Run, or predict an already queued wake.

To enable the optional Codex diagnostic, set **Codex executable for local diagnostics**, **Exact Codex version for local diagnostics**, and **Required Codex executable SHA-256 for local diagnostics** with an independently verified digest. Use the native binary, not a command shim or a symlink, and restart the worker. A missing or invalid digest leaves diagnostics disabled, and a mismatch prevents launch. The probe checks the selected file, not the OS loader or provider identity. The probe uses a fresh profile, does not sign in or send a model turn, and only offers offline model choices after the observed version matches the pin. It does not grant dispatch authority.

For a Linux/Windows comparison, export fixture evidence on each host from the same clean commit. Pass a JSON array containing those one or two export objects to `python -m scripts.compare_fixture_platforms` on that commit. The comparison distinguishes missing observations, differences, and matched fixture results. It checks the committed matrix and report consistency, but does not authenticate a host or certify the installed application.
