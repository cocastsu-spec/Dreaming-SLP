# Acceptance ledger

Release: NOT READY. Linux domain tests and portable Orca CI are not installed Windows acceptance. See the [verified Orca CI checkpoint](orca-ci-evidence.md) for exact commits, checks and limits.

| ID | Product status | Candidate evidence |
|---|---|---|
| E01 | NOT_RUN | No product-level evidence yet |
| E02 | NOT_RUN | No product-level evidence yet |
| E03 | NOT_RUN | No product-level evidence yet |
| E04 | NOT_RUN | No product-level evidence yet |
| E05 | NOT_RUN | No product-level evidence yet |
| E06 | NOT_RUN | No product-level evidence yet |
| E07 | NOT_RUN | No product-level evidence yet |
| E08 | NOT_RUN | No product-level evidence yet |
| E09 | NOT_RUN | No product-level evidence yet |
| E10 | NOT_RUN | No product-level evidence yet |
| G01 | NOT_RUN | No product-level evidence yet |
| G02 | NOT_RUN | No product-level evidence yet |
| G03 | NOT_RUN | No product-level evidence yet |
| M01-T01 | NOT_RUN | No product-level evidence yet |
| M01-T02 | NOT_RUN | No product-level evidence yet |
| M01-T03 | NOT_RUN | No product-level evidence yet |
| M01-T04 | NOT_RUN | No product-level evidence yet |
| M01-T05 | NOT_RUN | No product-level evidence yet |
| M02-T01 | NOT_RUN | No product-level evidence yet |
| M02-T02 | NOT_RUN | No product-level evidence yet |
| M02-T03 | NOT_RUN | No product-level evidence yet |
| M02-T04 | NOT_RUN | No product-level evidence yet |
| M02-T05 | NOT_RUN | No product-level evidence yet |
| M03-T01 | NOT_RUN | No product-level evidence yet |
| M03-T02 | NOT_RUN | No product-level evidence yet |
| M03-T03 | NOT_RUN | No product-level evidence yet |
| M03-T04 | NOT_RUN | No product-level evidence yet |
| M03-T05 | NOT_RUN | No product-level evidence yet |
| M04-T01 | NOT_RUN | No product-level evidence yet |
| M04-T02 | NOT_RUN | No product-level evidence yet |
| M04-T03 | NOT_RUN | No product-level evidence yet |
| M04-T04 | NOT_RUN | No product-level evidence yet |
| M04-T05 | NOT_RUN | No product-level evidence yet |
| M04-T06 | NOT_RUN | No product-level evidence yet |
| M05-T01 | NOT_RUN | No product-level evidence yet |
| M05-T02 | NOT_RUN | No product-level evidence yet |
| M05-T03 | NOT_RUN | No product-level evidence yet |
| M05-T04 | NOT_RUN | No product-level evidence yet |
| M05-T05 | NOT_RUN | No product-level evidence yet |
| M06-T01 | NOT_RUN | No product-level evidence yet |
| M06-T02 | NOT_RUN | No product-level evidence yet |
| M06-T03 | NOT_RUN | No product-level evidence yet |
| M06-T04 | NOT_RUN | No product-level evidence yet |
| M06-T05 | NOT_RUN | No product-level evidence yet |
| M07-T01 | NOT_RUN | No product-level evidence yet |
| M07-T02 | NOT_RUN | No product-level evidence yet |
| M07-T03 | NOT_RUN | No product-level evidence yet |
| M07-T04 | NOT_RUN | No product-level evidence yet |
| M07-T05 | NOT_RUN | No product-level evidence yet |
| M08-T01 | NOT_RUN | No product-level evidence yet |
| M08-T02 | NOT_RUN | No product-level evidence yet |
| M08-T03 | NOT_RUN | No product-level evidence yet |
| M08-T04 | NOT_RUN | No product-level evidence yet |
| M08-T05 | NOT_RUN | No product-level evidence yet |
| M09-T01 | NOT_RUN | No product-level evidence yet |
| M09-T02 | NOT_RUN | No product-level evidence yet |
| M09-T03 | NOT_RUN | No product-level evidence yet |
| M09-T04 | NOT_RUN | No product-level evidence yet |
| M09-T05 | NOT_RUN | No product-level evidence yet |
| M10-T01 | NOT_RUN | No product-level evidence yet |
| M10-T02 | NOT_RUN | No product-level evidence yet |
| M10-T03 | NOT_RUN | No product-level evidence yet |
| M10-T04 | NOT_RUN | No product-level evidence yet |
| M10-T05 | NOT_RUN | No product-level evidence yet |
| M11-T01 | NOT_RUN | No product-level evidence yet |
| M11-T02 | NOT_RUN | No product-level evidence yet |
| M11-T03 | NOT_RUN | No product-level evidence yet |
| M11-T04 | NOT_RUN | No product-level evidence yet |
| M11-T05 | NOT_RUN | No product-level evidence yet |
| M12-T01 | NOT_RUN | No product-level evidence yet |
| M12-T02 | NOT_RUN | No product-level evidence yet |
| M12-T03 | NOT_RUN | No product-level evidence yet |
| M12-T04 | NOT_RUN | No product-level evidence yet |
| M12-T05 | NOT_RUN | No product-level evidence yet |
| M13-T01 | NOT_RUN | No product-level evidence yet |
| M13-T02 | NOT_RUN | No product-level evidence yet |
| M13-T03 | NOT_RUN | No product-level evidence yet |
| M13-T04 | NOT_RUN | No product-level evidence yet |
| M13-T05 | NOT_RUN | No product-level evidence yet |
| M14-T01 | NOT_RUN | No product-level evidence yet |
| M14-T02 | NOT_RUN | No product-level evidence yet |
| M14-T03 | NOT_RUN | No product-level evidence yet |
| M14-T04 | NOT_RUN | No product-level evidence yet |
| M14-T05 | NOT_RUN | No product-level evidence yet |
| P01 | NOT_RUN | No product-level evidence yet |
| P02 | NOT_RUN | No product-level evidence yet |
| P03 | NOT_RUN | No product-level evidence yet |
| P04 | NOT_RUN | No product-level evidence yet |
| P05 | NOT_RUN | No product-level evidence yet |

## Foundation checks

Six Linux tests cover serialized mutation, receipt replay, scoped reads, rollback and Stop fencing. No acceptance row is promoted on that evidence alone.

## Kernel and Runbox checks

Linux domain/fixture tests exercise dependency gating, rejection of a foreign or stale review, same-Peer revision with a new-thread negative control, and fenced launch after Stop. The Git backend creates detached worktrees pinned to a full SHA, with distinct data and temporary folders. It refuses an OS-isolation request rather than treating a worktree as a sandbox. Release preserves runtime evidence and refuses to discard dirty files.

The local Runbox Python runner, snapshot capture and worktree cleanup acquire the same per-allocation guard. Cleanup retains a clean worktree while that runner is active, and an interrupted or timed-out run leaves the guard for host reconciliation. Do not clear it based on age; first establish that no matching execution remains. Snapshot capture also rejects changes it observes in Git inventory or file metadata while reading. This does not freeze external editors, track native dispatch, or prove that a process tree stopped.

Restore requires coverage of every tracked base path. It does not register an allocation as runnable until all manifest entries have applied. A failed write preserves the partial worktree for reconciliation instead of returning it as a successful retry.

The copied package runtime also checks a private snapshot round-trip through independent processes. The trusted host must supply the exact Run/Task selection and a separate snapshot grant; neither the panel nor stdio offers file contents. The fixture reconstructs modified, deleted, and untracked files into a fresh allocation, and confirms that the neighboring worktree and dirty base checkout are unchanged. A fresh allocation grants no application ownership and this does not certify installed or cross-host restore.

## 1.3.0 interoperability

The Windows reference archive was verified against the documented SHA-256 and used as a read-only behavioral reference. Its worker explicitly requires drive-letter paths and executables ending in `.exe`, and the adapter contains Windows-specific profile and process code. The portable domain does not yet replace or wire into that worker. Neither native Orca integration nor the legacy data opening/rollback gate is verified.

The new worker registration was exercised from Node using an Orca API fixture and a real Python process. It does not require a child shell. The fixture checks Unicode data, panel scoping, foreign Run denial, and persisted Stop. A later Windows smoke check did load and install the staged plugin into a separate Orca Desktop 1.4.290 test profile. On `359ef9f76826ac50c31f804fc2d4974da5f06089`, the installed panel rendered; after first-run Python setup and a worker restart, its Create control saved one Run. Independent readback found the exact objective and sequence in the test profile’s SQLite database. The Run index and last-open selection were also present on disk. An Orca first-run overlay blocked further visual interaction; that is not evidence that the Run was lost. Native provider dispatch, account migration, production installation, motion, and integrated journeys remain unchecked. No table verdict changes from this partial smoke check.

The bridge refuses an observed link, reparse point, or hard-linked SQLite database or sidecar before opening the runtime store. This is a guard for accidental or pre-existing aliases, not a sandbox or a guarantee against concurrent filesystem replacement by the OS account that owns the profile.

## Native Codex handshake (Linux, isolated profile)

The local Codex CLI `0.172.0-alpha.2` App Server accepted `initialize` over stdio. It rejected a no-login, read-only ephemeral `thread/start` in the sandbox helper, so the probe reports `sandbox_unavailable` and did not send a turn. No credential or shared profile was used. This is transport evidence only, not M03 or cross-account continuity acceptance.

Run the same credential-free probe with a fully qualified executable path:

    python -m dreaming_slp.native_probe /absolute/path/to/codex

On Windows pass the absolute Codex executable path, quoted if it contains spaces.

A separate, synthetic Codex 0.172.0 protocol fixture checked readback of the
same persistent thread, session, worktree and an exact previously completed
turn. It uses
[metadata-only thread/read](https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/app-server-protocol/schema/typescript/v2/ThreadReadParams.ts)
and a bounded
[thread/turns/list](https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/app-server-protocol/schema/typescript/v2/ThreadTurnsListParams.ts)
with items disabled. Same-label replacement thread/session, missing or
interrupted prior turn, and unexpected items fail the check. No account,
native session or user history was queried, no turn was started, and no
product acceptance row changed.

On [Windows Server x64 CI](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48248153721),
the pinned Codex 0.173.0 binary started and read back two distinct empty
ephemeral threads in an unauthed, isolated profile. Exact revision
`4cc59d4010d13c3c8117566aa08315d688f08c01`, artifact `16257357073`, ZIP SHA-256
`974acd44e08b72e336ce56b135438edc2f2f8ec124edb0a3d00c27d200b815f1`.
No turn, saved conversation, account migration, or installed Windows
acceptance was verified.

On [the Windows Server x64 cold fixture](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48249834300),
the exact pinned Codex binary quit, a new process read and reopened the same
saved thread with its original work directory and completed turn, and then
completed another turn on that thread. Both replies came from a loopback
model stub, not a provider account. Exact revision
`87b2196295a0285d9a0cb01f86a57cde3c911ab9`, artifact `16258492478`, ZIP SHA-256
`1901949d8b2d799623d564f77f4bbac69357943255b150d7819eb25abacaeb1b`.
This does not verify an account switch, an Orca UI workflow, or an end-user
Windows installation.

On [the same-Peer review fixture](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48251241329),
the real Dreaming-SLP dispatcher returned a review correction to the original
Peer, Codex thread and Git worktree after a cold restart. The reviewer and Lead
accepted attempt two. Exact revision `0d0a32c34e4db5d431f378a20246ec8de6da904e`,
artifact `16259565205`, ZIP SHA-256
`15ace72aada10e9b4bf9256177e378ffa7346c5df88945194d89c298e2829281`.
The model replies were simulated on loopback. This is not evidence of the
installed Orca workflow, live provider, or an account switch.

[The scoped Peer activity fixture](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48252667216)
observed idle, running and idle on real Codex via the authorized Supervisor
while the logical task remained in progress. The model reply was simulated
on loopback. Exact revision `a32750dd937c1e846eb32949eef24a4a658f2e1e`,
artifact `16259925631`, ZIP SHA-256
`d78d57904867dfb596f65a0408df42d43095a824d98bdab94c4a6d7bd49f6660`.
This is not an Orca UI, provider sign-in, or Stop confirmation.

The owner-scoped read separately checks the selected Run, store, sequence,
Peer and attempt both before and after an optional host observation. It
does not act as Supervisor, connect to a provider itself, or reveal native
IDs. Without a trusted host observer it returns unavailable; this path is
not yet a live observation in the default installed Orca panel. The manual
Peer check displays its latest scoped read separately from the durable task
state. Its renderer fixture verifies switching Runs discards the old result;
an unconfigured host displays unavailable, never idle.

An explicitly composed trusted worker may provide an in-process
`readPeerObservation(scope, {signal})` callback. The worker verifies the
owner and exact live assignment before the call, then checks the unchanged
Run and store again before sharing a bounded running or idle result. The
callback must already have authority over the actual provider binding. A
renderer request, saved setting or environment string cannot configure it.
The packaged default still has no observer.

In the [installed Linux Orca fixture](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48258504014),
the genuine Peer button exposed a fresh unavailable message after a same-profile
reopen with no observer configured. Exact revision
`b3d545b975b7346cba56b279e98a36fc8fc43559`, artifact `16262421925`, ZIP SHA-256
`a51d60beabe89495b28ba50e001f04c8c5b65aad6560e65d30b56cbe263dae54`.
This is an accessibility-tree check of a truthful fallback, not an on-screen
geometry check or live runtime evidence.

A leased account switch whose native outcome is unresolved keeps the exact target
unavailable to other Runs even after lease expiry. The quota planner may reserve
an unrelated eligible alternate for a different Run, but cannot give the held
assignment another alternate. Lease expiry can fence the request; it cannot
prove a native cancellation. Only exact trusted readback establishing that the
specific switch was neither pending nor applied clears this kind of hold on a
live, matching Run. The SQLite fixtures do not exercise a real provider switch.

Runbox allocation keys reject reserved Windows device names on both platforms
before calling Git. The allocation directory must not be a file or reparse
point. Linux tests cover the rejection and an injected reparse attribute;
they do not establish Windows junction handling in the installed product.

The portable CI matrix exports a sanitized JSON receipt from each Linux and
Windows job after its tests and staging checks. The comparison job downloads both
receipts from that workflow run, reconstructs them against the same clean candidate,
and publishes `slp-fixture-comparison` for 14 days. A discrepancy or a skipped
fixture is visible in the artifact; a successful comparison means the packet was
valid, not that every fixture matched or passed. A missing input or wrong candidate
fails the comparison job. The workflow neither installs Orca Desktop nor promotes
installed acceptance rows.

Peer Stop from the Command Center shows the exact Run, Task, Peer and attempt
before confirmation. The worker also checks the database instance captured by the
owner's snapshot: a restore that reuses the same IDs still invalidates the old
control. The fixture verifies that the stale request leaves the restored Task
unchanged, and that a fresh exact request can stop an unsent launch. The fixture
does not measure native Stop latency or certify the installed GUI.

Files Changed and Worktree Retention from the panel bind each observation to the
database instance in the selected Run snapshot. A replaced database with the
same sequence, generation and attempt does not reuse an old observation. The
stale token is rejected before reading Git; the panel also rejects an older
observation if the database was replaced before its confirmation read.

On refresh, a lower Run sequence is still stale in the same database. The panel
only resets its selected-Run timeline and observations after a second consistent
read confirms a different database instance. Panel drafts remain isolated by
instance, and pending lookup, send and cancellation in the panel carry the
observed instance. No old submission is retried automatically. An unresolved
private submission journal from the previous database remains blocked rather
than being cleared by refresh.

The Command Center can explicitly launch or focus a local Lead when a trusted
in-process host supplies `register(orca, cfg, {readLeadAuthority})`. Its
authority must include the independently observed `storeInstance` for
the selected Run. The local controller carries that exact identity into
each journal/readback transaction; a restored profile cannot inherit
the old pending launch. The panel cannot supply host, agent, workspace or pane
identity. An explicit launch click consumes a one-minute, single-use offer tied
to the same Run sequence and the exact trusted no-prompt plan. A focus offer
rechecks the live Run and native binding; it confirms only the workspace,
not which pane has keyboard focus.
Normal packaged activation has no authenticated authority callback and reports
that fact. The host/SQLite fixture is not installed Orca evidence.

Bot history and active schedule rows can open a read-only summary of one
scheduled or other Bot Run. Opening it does not turn a Bot-owned Run into an
operator-owned Run. The lookup checks Bot ownership and exact Bot/Run membership
in one SQLite snapshot and gives only counts, phase and a recorded-evidence
flag. Task content, evidence locators and Run controls remain out of scope.

LocalRuntime records a continuity observation only after a provider migration's
verified verdict commits. It preserves the exact Run generation and Task attempt,
separates native and logical continuity, omits account/thread data and leaves
usage/cost unknown. Unverified or replayed moves do not add completed samples.
Collector failure leaves the migration receipt unchanged. The included migration
readbacks are fixtures, not authenticated native continuity evidence.

The Accounts panel can preview the Codex policy from a private regular file
explicitly configured by the local host via `DREAMING_SLP_QUOTA_POLICY_FILE`.
It uses the same bounded JSON candidate schema as `dreaming_slp.quota_preview`.
Use descriptive aliases, not emails or provider identifiers, and keep the
policy file outside source control and exported fixtures. The panel only accepts
a model name, never a path or account ID. It shows the eligible alias and reason
per candidate using cached observations and existing holds. A preview never
refreshes login or quota, reserves an account, or applies a migration.

The E08 portable registry rehearsal rejects a failed migration, verifies a
clean same-schema rollback, and retains both fixture user records when a
later rollback with new writes is blocked. The previous artifact cannot be
reactivated through ordinary promotion to bypass that check. There is no
legacy boolean override for data compatibility. This is not an installed
Orca upgrade or verified legacy data migration.

## E09 Peer list fixture

The pinned Orca renderer test mounts 20 synthetic Peer rows with reduced
motion enabled. It verifies the list filter, changes the selected Task to a
new attempt while the old Stop draft is open, refreshes into a reordered
list, switches to a neighboring Run and back, and confirms one Stop for
the exact new attempt. The mock host reports only an unsent launch; the
neighboring Run and other 19 rows are unchanged. The separate activity
reducer fixture checks duplicate, gap and stale observation handling.
Neither fixture measures input-to-ACK latency or proves a native provider
heartbeat, physical keyboard input, live Stop, or installed E09 acceptance.

### Local Kernel performance baseline (M14)

Run `python -B -m scripts.benchmark_local_kernel` from this checkout. Its JSON
reports the host platform, architecture, Python version, CPU count and elapsed
times from 21 sequential samples in a fresh temporary store with 20 assigned
fixture Peers. It measures a committed task event, a read of the resulting
event page, and a new Python bridge process returning the exact Run snapshot.
The displayed p95 uses nearest rank; runs with fewer than 20 samples omit it.
Compare measurements on the same host and configuration, not across unmatched
CI runners. The portable workflow attaches one exact-commit receipt per
hosted OS on the deployment branch. It does not enforce a timing threshold.

This is a local baseline, not a speed threshold or acceptance pass. It does
not open Orca, render the 20 Peer rows, call a provider, or measure real Stop,
wake or crash-resume latency.
