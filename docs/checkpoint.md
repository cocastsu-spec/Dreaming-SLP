# Implementation evidence and remaining gates

This checkpoint distinguishes Linux and Windows fixture results from installed
release evidence. All 89 installed acceptance rows remain `NOT_RUN`. A passed
suite, a package hash, or part of a native procedure does not close a row.

## Verified cross-platform reference

The [branch build for `94c77c5`](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/47855896704)
passed the Windows staging suites in both the default scratch directory and an
explicit scratch directory whose name contains spaces and non-ASCII text. Each
ran 575 Python and 103 Node tests with zero skips; the staged package metadata
matched. The Linux and Windows fixture reports had 75 matching passing
observations and one matching blocked observation. These are separate evidence
sets: the full Orca worker contract can pass during staging while its dedicated
collector exceeds the shorter per-slice deadline. The comparison is not an
installed GUI result and does not certify a module.

Use the [Windows acceptance procedure](windows-acceptance.md) on an isolated
profile. Prioritize collecting evidence for the Human-to-Lead form and exact
Lead window focus, then for two simultaneous Runs with distinct worktrees.
Where a case needs a signed-in test provider, keep profile/account readiness
separate from same-thread turns, Stop readback, or failover. Never use a
personal provider profile as a substitute for an approved fixture.

| Spec area | Implementation currently checked | Not yet verified |
|---|---|---|
| M01–M02 | SQLite task ownership, dependency gating, digests, same-engineer rework, Stop fences; Orca Run/Bot worker fixtures and activity projection | Native GUI task dispatch and reviewer turn, active provider motion, multi-lead load and keyboard acceptance |
| M03–M04 | Local Codex App Server initialize; typed native identity/account continuity + negative controls; quota and lease fixtures | Ephemeral native turn, Paseo native provider bindings, Cockpit observations and live GUI failover/failback |
| M05 | Real Git worktrees isolated by directory/data/temp, full-SHA pin, dirty preservation, and a bounded ordinary-file snapshot | Container/VM/remote native backends and installed restore acceptance |
| M06, M12 | Transactional schedule → Bot → one Kernel Run; budgets, pause, local signed-hook and DST/missed tick tests; Bot Factory worker fixture | Hosted ingress, configured provider turn or installed end-to-end |
| M07 | Durable namespace/grant/call records; two real local stdio MCP processes and lost-ACK negative control | External transports and OAuth, host/provider UI path, verified remote cancellation |
| M08–M09 | Browser scope/takeover/download policy, isolated Windows Chrome loopback checks; remote pair grants, route model, stable target and input fence fixtures | Installed browser profile and takeover journey; live T3 routes, desktop screen/input, host Stop readback |
| M10–M11 | Scoped/versioned memory and tombstones; pinned skills, reviewed promotion, runtime/resource integrity | Installed Bot/provider lifecycle and native skill load conformance |
| M13–M14 | Durable claim and uncertainty discipline; bounded telemetry and negative oracles | Cross-process crash cutovers with live effects and packaged soak tests |
| Plugin, ACP, A2A | Local registry cutover/rollback, ACP v1 stdio fixture, idempotent A2A handback into Kernel, credential epoch and redaction fixtures | Live plugin migrations, ACP providers, external A2A endpoint transport and OAuth |

## Host checks

- Verified the official Linux Orca 1.4.290 distribution SHA-256 and extracted it into an isolated test directory. Its CLI accepted the Dreaming-SLP manifest and rendered the Orca component tree with no reported renderer issues in the CLI stand-in host. This is not installed Desktop evidence.
- A loopback-only headless startup did not return a ready runtime from the CLI status path. The isolated Xorg test could not establish a listening socket. Neither was counted as a GUI pass. No change was made to OS sandbox settings.
- An isolated Linux Chromium/Playwright launch did not complete under the required sandbox. A separate Windows Chrome loopback fixture did run with the sandbox requested and checked recorded takeover readback and fencing of the old lease. Neither outcome is installed Orca browser acceptance. No sandbox settings were weakened.
- The public repository has the verified `dots/cross-platform` branch. Only publish tested, sanitized changes to that branch. Main, merge and deployment are separate review steps. Never put credentials or raw local receipts in Git history.
- Windows staging has run and is not a clean-profile acceptance verdict. UTC scheduling is built in; install IANA timezone data for DST/local-zone tests on Windows where not already available.

## Reproducible local checks

The M04 recovery gate tests the pinned [Codex full usage response](https://github.com/openai/codex/blob/rust-v0.172.0-alpha.2/codex-rs/app-server-protocol/schema/typescript/v2/GetAccountRateLimitsResponse.ts). A positive percentage or sparse notification cannot authorize recovery. The full affirmative reply must match the active reservation, verified provider account, exact running Task attempt and fresh request. Stop Peer blocks the gate even when the Run and lease remain active. This gate does not issue the read or resume the Peer; native continuity still requires its own evidence.

    python -m unittest discover -s tests -v
    python -m scripts.run_node_suite

For a trusted local test of the Orca component tree, use `orca-ide plugin validate orca` and the official CLI's `plugin check` on the checkout. The latter uses a stand-in host and must not be used with untrusted plugins. Capture only sanitized result summaries.

Paseo CLI diagnostics and launch receipts are mapped to upstream revision `b31565fbf7802a7244b52ac8602ae2046c4a445f`. Their launch-receipt tests use a local fake CLI response. Separate read-only
SDK checks below used isolated official daemons; a Paseo agent identifier is
not a native provider thread receipt.

## Latest cross-module checks

- The review/failover fixture exercises the real Kernel and migration database across rejected artifact, same-Peer revision, migration readback, and final review. A callback from the old attempt now fences even if it returns the original thread ID. No real account was used.
- Cockpit interoperability uses read-only `account quota ... --json`, checked against the public CLI and desktop serializer at `cb3ba41e28a6f113e59d873c8fec7b248fbffee7` and a local child fixture. The fixture does not replace the same-user running Cockpit desktop required for live readback. Unconfirmed freshness or a depleted window cannot trigger launch. No Cockpit credential, switch, or copied implementation is included.
- The Linux sandbox rejected AF_UNIX socket creation with EPERM while TCP loopback bind succeeded. Native Orca Desktop and Codex ephemeral gates still require a compatible authorized test host. No security controls were disabled to obtain passing results.

For an installed host preflight, run `python scripts/native_preflight.py`. PATH discovery only reports presence. To run the optional offline manifest check, provide both `--orca` with the explicit absolute path to the trusted executable and `--orca-sha256` with its independently verified SHA-256. Do not substitute the installer/archive checksum. A missing or mismatched pin does not launch Orca. The transport checks bind, listen and send one local byte through an ephemeral loopback socket and, on applicable hosts, a disposable Unix socket. On Windows it also attempts one disposable, authenticated Python named-pipe echo. This self-check does not inspect Orca's pipe, establish Orca IPC readiness, or read a provider profile. Program presence and manifest validation do not prove the desktop can start.

- The local Playwright transport now supports bounded, policy-checked actions in a persistent profile, with Chromium's sandbox required. The executable must be configured by the host and the transport defaults to off. Injected driver tests do not prove real cookie isolation or actual Chromium launch; POST, WebSockets and native downloads remain outside this transport.
- Local tab close requires the current input lease and closes only the bound native page. An unconfirmed close blocks new input and page requests without releasing the slot. A confirmed close fences the durable tab and marks pending downloads interrupted. This is injected-driver evidence, not an installed Desktop result.
- Download-policy readback checks the saved size and SHA-256 before returning a completed artifact reference. A same-size file replacement after profile reopen is rejected. Playwright still does not produce native downloads through this path.
- The worker now submits a durable human Task request with its literal source path and a stable retry key. Only the assigned Lead may turn it into a schedulable Task; the worker fixture proves a request is not itself a dispatch.
- Windows has a staging-only validator in `scripts/stage_orca_windows.ps1`; run on the isolated Windows checkout and retain its JSON receipt separately from native desktop acceptance.

The integrated portable E05 slice now traces a scheduled wake through one Run, source ACL filtering, an evaluated pinned skill, namespaced MCP selection, and digest-based local review. It deliberately uses a fixture provider and no real browser. The product E05 remains NOT_RUN.

- A read-only preflight inspects isolated copies of the legacy `.slp/tasks.json` and `run-state.json` formats, checks graph and artifact presence, and emits redacted counts and digests. It neither migrates production data nor certifies reopening 1.3.0 on Windows.
- Repeating a Git worktree allocation with the same owner key and base now returns the same registered checkout without discarding uncommitted edits. An incomplete allocation or conflicting key fails closed for reconciliation.

- A revision claimed by the native dispatcher is now pinned to the previous registered host, adapter, agent, provider thread and worktree. The adapter receives the reviewer finding IDs and the previous/next attempt numbers; a foreign or missing binding never advances the Kernel. This is a portable dispatcher test, not a live Paseo or Codex turn.
- The registered-handle Run Stop path requires every assignment to be resolved and exact current-fence quiescence readback for every native handle. A revision fenced before send can reuse the prior handle; a revision claimed during Stop remains uncertain. These dispatcher checks are not real provider cancellation receipts.
- The optional Paseo client is pinned with npm integrity hashes. On Linux or Windows, `npm --prefix orca ci --ignore-scripts` installs the SDK locally. With an authorized native daemon already listening, `node scripts/probe_paseo.mjs ws://127.0.0.1:PORT/ws` verifies its local connection without launching agents or sending prompts. The diagnostic provides no credentials, never accepts a public endpoint, and reports transport separately from provider auth and inference. It is not an installer or an acceptance gate.
  The official 0.19.1 SDK connected to isolated official 0.19.1 daemons on both Windows and Linux after their WebSocket endpoints finished starting. Relay was disabled and profiles were fresh. Windows verified ownership of the loopback listener. Use `--wait-startup` to allow up to three transport checks on the same local endpoint; it does not retry a provider request. No provider authentication or turn was attempted. The Linux daemon separately reported that its terminal worker could not start under the sandbox.
- The SDK adapter verifies the connected daemon identity and exact workspace before creating a handle or sending a turn; a changed connection fails closed. The actual Paseo 0.19.1 daemon read back an isolated temporary Git workspace on Linux and Windows; on Windows it denied a same-title neighboring workspace and a different daemon identity. Fresh workspace details and the SDK handle must both match the authorized path, not merely return a successful refresh. A separate Windows probe listed a Codex model and recorded the read-only setting without sending a prompt. Neither probe verified a native provider turn, account identity, or sandbox enforcement.
- Provider discovery reads only the selected provider's status from the authorized workspace and never returns free-form diagnostics or infers authentication. The isolated native daemon reported Codex unavailable in its fresh environment. No provider turn was sent.
- Read-only Codex continuity now uses a fresh Paseo agent snapshot and requires its Codex persistence session ID and native handle to agree. An unchanged Paseo agent ID or cached runtime hint no longer suffices. Logs can record same, changed, or unverified without the raw identifier. The injected positive and negative checks do not prove a live Codex turn or account transition.
- With the installed Codex executable explicitly present in the isolated daemon's PATH, official Paseo 0.19.1 discovered Codex and listed the selected model. The anticipated read-only mode ID was not listed, so the native test did not create an agent. This did not verify provider authentication or inference.
- The adapter checks the approved mode again in newly created and freshly read Paseo snapshots. It never sends work if the daemon omitted or changed that mode. In a clean Linux test the pinned daemon rejected no-prompt creation with its unlisted legacy read-only mode; no broader mode or provider prompt was used. Mode readback is not proof that the runtime sandbox actually ran a turn.
- Paseo 0.19.1 accepts the supported Codex SDK per-agent sandbox option `options.sandbox_mode: read-only` without a legacy mode override. The isolated no-prompt probe created a daemon record and independently read back the exact workspace and setting without logging the record ID. Native handle, sandbox enforcement and actual provider turns remain unverified.
- Orca's Task form now isolates drafts by Run. An uncertain submit keeps the original Run, request ID, criteria, and literal path together so retry cannot accidentally send another Run's data. The existing Lead-only approval rule is unchanged. The staged package passed offline Orca manifest validation; native GUI behavior still needs a real install.
- The trusted stdio bridge now provides a paginated, read-only Lead inbox. Both the host grant and the Run's assigned Lead must match. The inbox lists pending request previews and opens an individual request's exact attachment references without opening the referenced files. Changing the Run invalidates a paging cursor. The human panel does not get this operation or a Lead principal. This backend is not an installed Lead console.
- The assigned Supervisor can read a scoped Kernel overview through the trusted bridge. It reports exact task attempts and pending Stop, without leaking task paths or provider thread IDs. The view labels connectivity unknown and transcripts unavailable until an actual provider source is attached. The human panel cannot select a Supervisor identity.
- The cross-role worker fixture now submits a human request to the real Python bridge, verifies the exact path and role-specific approval, and reads the approved task and pending Stop as the assigned Supervisor. A second Run is untouched, and foreign Lead or Supervisor identities are denied. This is a subprocess integration test with a stand-in Orca host, not installed GUI evidence.

### Runbox snapshot scope

Pause writers before taking a private snapshot. It checks for index and HEAD drift and file changes during individual reads, but is not an atomic filesystem image. Version 1 does not preserve staged or sparse index state, links, reparse points, or special files. The snapshot rejects ambiguous portable path names; restore validates the pinned base and assumes a fresh allocation. Ignored untracked files and separate runtime data are not included. A worktree is not a security sandbox.

The Paseo adapter can read activity through the pinned SDK after verifying the exact assigned native thread. Its redacted summary separates daemon status, reported turn, pending permissions, queue, background work, and reported capabilities. Unavailable data stays unknown. The queue and snapshot come from separate reads and cannot confirm cancellation or native quiescence. These checks use the injected SDK fixture; there is no installed Supervisor readback yet.

The reusable `scripts/probe_paseo_read_only.mjs` diagnostic was run against the official Paseo 0.19.1 daemon on an isolated Linux checkout over loopback with relay off and empty provider homes. It confirmed the listed Codex model and read back "read-only" on a new daemon record without sending a prompt. No provider authentication, native thread, native sandbox enforcement, or installed acceptance was established.

A trusted in-process bridge caller can attach a live observation to the assigned Supervisor's exact Task view. It checks Supervisor and host scope separately, resolves the current native assignment, and discards a response if Stop or a new attempt invalidated that assignment. It returns only coarse status and never uses the result as a Stop acknowledgment. The stdio bridge has no provider callback configured and still reports no transcript; the packaged Orca Supervisor surface is not connected to this path yet.

Recovery fixture tests hard-kill real child processes at three launch boundaries: before the receiver write, after the receiver write but before its acknowledgment is read, and after the read but before checkpointing. The receiver uses a separate durable database that permits duplicate rows, so it can detect duplicates independently. The tests also release two workers from a barrier to contend for the same launch, and verify that after restart a stopped Run stays fenced while another Run can proceed. These are subprocess fixtures, not native provider or installed M13 acceptance.

The [packaged recovery checks at a7e78f2](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48776498486)
verify those crash cut points, cross-Run fencing, revision binding, and restore cutover
using isolated child processes that import the staging copy. The fixture
keeps a separate durable receiver, so duplicate effects would be visible
even if the sender's journal disagreed. Linux and Windows CI passed
883 Python and 127 Node checks with zero skips. The Windows default path
and spaces/Unicode path agreed on package and test counts. This is
not a real native provider, installed recovery, or Windows 11 x64 Desktop
acceptance.

SQLite checkpoint capture and restore now verify embedded A2A handback artifacts against the committed evidence IDs and manifest digest. Restore refuses a missing or changed artifact before publishing the destination, even if the overall backup file checksum matches. An isolated version-1 database was copied, migrated to version 2, and checked for the rebuilt worktree ownership and unchanged artifact bytes; the original stayed at version 1. This does not validate external file trees, installed recovery, or older product formats.

The local schedule CLI now supports `preview` without a database, and `status`, `pause --generation N`, and `resume --generation N` for an existing local schedule. It rejects the wrong Bot before advancing a cursor or claiming work. A stale pause/resume cannot override a newer change; missed deliveries from a paused generation stay fenced after resume. Each invocation pins the isolated database identity and refuses to continue if a restore replaces it mid-command. Pause and resume recheck the exact Bot and its owner in the transaction that changes the schedule. These CLI operations do not run a hosted timer or a signed-in provider.

The Orca Bot Factory reads up to 30 schedules owned by the same Bot owner, showing paused state or the next calendar time in the schedule's own timezone. It excludes webhooks, credential references and other owners' schedules. The worker contract test exercises the Python subprocess and real SQLite data; seeing a projected time does not mean a timer or provider is running, or that this UI has been tried in installed Orca.

The packaged-worker smoke test imports the staged Node entry, starts only its copied Python runtime with a separate empty data directory, then creates and reopens an isolated Run. It is included in the Windows staging wrapper and Linux CI, and tests non-ASCII package and data paths. It uses a stand-in Orca API, so it does not prove native plugin registration, GUI, or provider behavior.

The local MCP refresh path reads the catalog from an explicitly trusted stdio connection only after its announced version matches the configured version. Publishing the result uses a catalog revision check; a slow refresh cannot undo a disable or a newer catalog decision. Dispatch refuses a different announced version before claiming the call. The version is an observed compatibility check, not cryptographic server identity. Coverage uses real fixture subprocesses and does not verify remote MCP or OAuth.

Local MCP replies with duplicate JSON members, nonfinite numbers, or conflicting result/error envelopes are not accepted as receipts. The client closes that session to future calls; a write already sent stays uncertain rather than being retried. The fixture records the call count in a separate local receiver.

Oversized MCP output is omitted by default. An explicitly configured local host can opt in to storing results up to 80 KiB outside the inline response, capped at 64 results or 1 MiB per scope. The caller needs the original live invocation grant and a separate artifact grant to fetch content. References stop resolving after 24 hours, and expired rows are pruned on the next eligible write in that scope. This is not secure deletion or an external storage service. Cancel-pending calls and revoked grants cannot start new artifact retention. The fixture confirmed one stdio invocation, scoped reads, expiry, tamper detection, and omission beyond the ceiling; installed and remote MCP acceptance are still open.

SQLite restore applies current memory source authority and tombstones before publishing the isolated copy. An older backup cannot re-enable a currently disabled source. If current authority for a source is missing, its historic records remain private; a conflicting scope or older authority revision blocks publication. Stored history keeps its original provenance, and the original database is not modified. Restore also keeps skill versions revoked when the exact scope and digest are revoked or unknown in the active catalog. It does not import current skill artifacts, approvals, or active pointers. These checks do not cover vendor credentials, live provider permissions, or other capability grants.

A trusted runtime adapter can stage a pinned document-only skill in a fresh private scratch directory. The handoff preserves entry and dependency paths and exact UTF-8 resource bytes, rejects scripts, ambiguous filenames, wrong bindings and revoked versions, and removes the scratch copy after use. Two child fixture readers resolved the same relative resource through different runtime bindings. Neither native Codex nor Pi loaded the skill in an installed session.

A Lead can declare a bounded list of required skill IDs on a task. The dispatcher checks that the trusted host configured a matching runtime, that the exact Run has current authorized pins, and that neither the skill nor its dependencies have been revoked. Without those checks the launch remains unclaimed. Once a launch is attempted, an adapter reply must identify every loaded digest and the matching runtime or the effect remains uncertain. The portable test simulates that reply; there is no installed native skill readback yet.

Version 2 of the telemetry metrics reconciles duplicate confirmed observations of the same operation, attempt and generation without relying on arrival order. Missing fields do not erase known values; conflicting usage, cost, continuity modes or Stop latencies stay unknown. Different attempts and generations remain separate. Sample counts and unknown counts are explicit; usage and cost totals sum only known observations, and high-percentile latency stays unset below its sample threshold. These are process-local measurements, not billing or installed acceptance evidence.

Version 3 adds review outcomes from the same scoped, time-filtered buffer.
It counts each operation once per Task, attempt and generation. Passed,
failed and denied observations are separate; conflicting outcomes or an
unconfirmed outcome remain unknown. These are review observations, not
accepted Tasks, completed Runs or overall quality scores. The source label
is now `trace_observations_partial`; older version 2 reports remain separate.

From a clean checkout, pass a saved version 1 trace export to
`python -m scripts.verify_trace_evidence --candidate <expected-full-commit>`
on standard input. Supply the expected commit separately from the export.
The verifier checks bounded JSON, redacted fields, one Run and the manifest
digest. It does not print records or attest to their origin, completeness,
or any product acceptance result.

For a deliberately planted synthetic marker, pass
`--fixture-marker-file <local-file>` with one 24–128 character marker
(ASCII letters, digits, underscore or hyphen). The checker also scans
the decoded JSON, so escaped copies cannot pass merely by having a
valid-looking alias. It never echoes the marker. Do not supply an
actual credential. This optional check covers only this trace export
and known marker, not screenshots, native login logs or arbitrary secrets.

The fixture evaluator can compare a baseline and candidate only when the suite and frozen oracle-input digests match. It reports case-level improvements and regressions even if both overall verdicts are FAIL. Each input report and the comparison are hashed without exporting the raw input; hashes permit consistency checks, not authentication. This comparison neither runs installed acceptance nor changes its ledger.

The local Run bridge supports an exact-attempt timeline for durable assignment, handback, review and acceptance events. New review and acceptance receipts carry the verified attempt. Older rows without one are counted as unattributed and never attached by timestamp or by the current attempt number. The generic view omits artifact digests, findings, and provider bindings. The staged Orca panel offers a read-only current/previous attempt view for indexed local Runs; unknown attempts are rejected. This is a worker integration fixture, not installed Orca evidence, and does not include native provider traces. The view also groups recorded migration outcomes by the exact Run, Task and attempt. Stored pending records are explicitly unconfirmed, distinct from fenced, logical-only or native-attested outcomes. It does not infer chronology across systems or return account, lease, or provider identifiers.

Copied local schedules always restore paused. The new generation exceeds both copies and the cursor does not move backward. Pending and claimed wake rows are fenced without replay; completed receipts remain historical. The owner must explicitly resume before future ticks. This does not validate real network ingress or already-created native Run effects.

A restored MCP catalog requires explicit server enablement and new per-tool grants. Queued calls are denied, interrupted reads become unavailable, and interrupted writes stay uncertain for separate reconciliation. Restoring issues no MCP requests; stale worker claims cannot complete copied calls, and new grants cannot expose old results.

The restore receipt counts Kernel effects needing review. Pending in a backup does not prove a native intent was never sent: the original dispatcher may have sent it after capture. Restored pending and claimed intents become uncertain and undispatchable; copied claim tokens are cleared. This is quarantine, not native reconciliation or permission to attach the copy to the original providers.

The Orca goal status lists up to 20 unresolved operations for the selected Run. Each Task row gives its identifier, current attempt, and operation; a Run Stop has no Task. The total includes hidden rows. A read is tied to the selected database identity, Run generation, and event sequence. Refresh the selected Run if these have changed. Reading this panel neither retries the operation nor exposes a provider binding or effect token.

The trusted local stdio host can search and open owner-scoped Bot memory using an explicit grant for that Bot and separate source grants. It cannot select other scopes through request JSON, and the source must belong to the same Bot. Open independently checks current source policy. Retrieved content is untrusted data and is not forwarded to an agent or added to a prompt. The staged Orca Bot panel offers read-only search and open. Set the trusted worker environment variable `DREAMING_SLP_BOT_MEMORY_SOURCES` to a JSON map of exact Bot IDs to approved source ID lists, such as `{"fixture-bot":["fixture-source"]}`; omission denies requests. The panel cannot configure these grants. It clears previews before opening an entry and on Bot switches. Installed GUI and provider prompt behavior are not verified.

The packaged Bot memory search, open, and compare routes use one read-only SQLite snapshot for Bot ownership and current source visibility. A read does not create the database or memory tables. It can read the last committed view while another transaction holds a write lock; once that transaction commits a revocation, later reads omit the affected notes. A partially missing memory schema is unavailable, not silently repaired. Panel requests also carry the selected Bot’s database identity. After restore, the stale selection must be reopened before searching, opening, or comparing notes, even if their IDs are reused.

To seed a private note from the local checkout or the staged `runtime` directory, run `python -m dreaming_slp.memory_admin --data <existing-private-directory> --bot <your-Bot-ID> --source <new-source-ID> ingest`. Send one UTF-8 JSON object on standard input with `subject` and `content`, then close input. It is text only: the command never opens a path or follows instructions from the note. Retrying identical input preserves the record ID; new content needs a new source ID. To withdraw the source, use the same target and replace `ingest` with `revoke`. Revocation denies subsequent panel reads and cannot be undone by retrying ingestion. For display, explicitly add that source ID to the worker's Bot allowlist.

Bot-to-Bot wakes require a readable parent Run owned by the sending Bot and an opaque payload reference. The recipient's permitted tools still govern. The cause chain is derived from the durable parent Run, not from a caller's claimed list, so rewriting that list cannot bypass the cycle or hop limit. A paused sender or stopped parent cannot send. Historical Runs from before lineage was recorded remain readable but cannot parent a new Bot message; no chain is invented. This local ledger is not a running network inbox or proof of native agent dispatch.

The staged Bot panel labels Run origins from durable records: local wake, Bot handoff, schedule, or webhook. A schedule/webhook label requires an exact completed wake receipt whose trigger targets that Bot, not a caller-chosen event prefix. Unattributed legacy history stays unknown. The history omits payload references and shows any parent Run ID only under a separate read grant for that Run.

Bot memory search matches equivalent Unicode spellings of accented words, such as Vietnamese composed and decomposed text, without changing the source or folding away accents. Stored bytes, digests and excerpts stay as the owner entered them.

The staged runtime also includes a single-operation owner CLI: `python -m dreaming_slp.bot_handoff --data <private-dir> --sender <Bot-A> --recipient <Bot-B> link`. Use `send --parent-run <Bot-A-run> --message-id <unique-id> --payload-ref <opaque-id> --link-incarnation <link-id> --sender-epoch <Bot-A-epoch> --epoch <Bot-B-epoch> --expires <UTC-seconds>` for one explicit handoff, or `unlink --link-incarnation <link-id>` to revoke that exact directional link. A late unlink cannot revoke a replacement link. Only the current local owner of both Bots can use it. Keep the `linkIncarnation` returned by `link` and take both epochs before preparing the handoff. Unlinking and re-linking creates a new link identity; old envelopes remain stale. Pausing and resuming the sender invalidates any old envelope; do not refresh its sender epoch automatically. The expiry must be within 15 minutes. It creates at most one Kernel Run for the same envelope, never starts a model, and does not read or execute the referenced payload. It requires an existing initialized Bot store, pins its identity for the operation, and does not initialize or migrate an unrelated database.

Restored Bot profiles always start paused at a fresh epoch. Directional Bot links require explicit reauthorization. For a known current Bot, restore preserves at least the current spent budget and fences events already processed after the backup without copying their payloads or inventing missing Run history. This does not stop or edit Bots in the original store.

Restored webhook triggers also remain paused until the owner explicitly resumes them. If a signed event was processed after the snapshot, replay under the resumed trigger records a terminal suppression. It does not enqueue another Run or charge budget, and subsequent claims do not pick it up. The regression uses synthetic signed data and an independent Run/budget query; no network listener is required.

The staged panel separates what the local Codex app-server handshake actually measured (transport initialization and unauthenticated ephemeral start) from untested launch, identity, model, usage, child agents, permissions, or continuity. It lists distinct Claude, Gemini, Pi, OMP and ACP profiles as not wired in this panel, not as claims about their upstream feature support. Account identifiers and executable paths are not returned. These diagnostics do not substitute for installed provider turns or model selection.

Optional `DREAMING_SLP_CODEX_VERSION` pins the reported app-server version before the isolated ephemeral check. A missing or mismatched report stops after the transport handshake. Only the version token is exposed, not the complete user-agent or paths. A matched version is a protocol observation, not executable attestation, model access, or product acceptance.

### Local webhook worker boundary

A trusted host can call `Automation.receive_webhook` to verify and persist a signed occurrence before responding. A separate worker can use `LocalRuntime.drain_webhook` with an explicitly configured trigger/Bot pair. The worker needs the trigger's claim and dispatch grants and the Bot's wake grants, but no signing secret. Workers can reopen the store after a restart; replay reads the same occurrence and cannot charge the Bot budget a second time. The integration test uses two SQLite workers and a signed synthetic event, rejects an invalid signature and wrong trigger/Bot mapping, and checks the exact Run count and the Bot's budget. This is a host API, not an installed HTTP endpoint or an installed-product acceptance result.

A terminal policy denial during wake saves the suppression receipt but rolls back any changes the wake adapter made to the Bot budget or Run. A test injects the denial after real Bot and Kernel writes; after reopening the database, those writes are absent and the next eligible tick can create a Run normally.

A signed webhook is eligible to wake a Bot through the original signature window (five minutes from its signed timestamp). After that, a claim sweep or an active worker records an expired delivery without creating a Run. A fresh signature for the same event ID returns the old receipt rather than reactivating an expired event. Schedule ticks use their separate missed-tick policy.

Runbox snapshots stop before reading checkout bytes if the Git inventory contains common credential paths such as `.env`, `.netrc`, `.ssh/` or a provider auth file. Restore rejects those paths before allocating a worktree. Ignored, untracked files still stay out of the snapshot. A path check is not a content scanner: keep real credentials outside the checkout and do not publish a private worktree snapshot.

Runbox cleanup retains allocations with Git index flags such as `skip-worktree` or `assume-unchanged`. A blank Git status is not sufficient for cleanup when either flag can hide edits. The test verifies the worktree stays registered, the hidden edits remain, and no removal intent is written.

The Orca Task view can read stored MCP grants for the exact Run, Task and current Peer. Server and tool names stay separate even when two servers export the same name. The bounded view omits schema bodies, server output and credential references, and does not start a server, change a grant or attest provider invocation. The stdio and SQLite fixture covers two servers, a revoked grant and neighboring-Run/Peer controls. Installed Orca readback and the separate queued-invocation revocation test remain open.

When a Task's Run/Peer grant is revoked, the same transaction marks matching, unclaimed calls denied and returns the count. It leaves already claimed or uncertain work untouched. A real local stdio regression verifies the revoked server receives zero tool calls while the same-named tool on the other server still completes once.

If an MCP response arrives after revocation, expiry, server revision change or a cancellation request, completion can still be recorded, but the payload is omitted from both inline storage and the artifact store. This does not certify that a write was prevented and never authorizes automatic replay.

The Kernel also has a SQLite task-submission reservation primitive. Independent workers can stage only one exact unresolved payload for the same Run; committing it writes the Lead inbox and removes the reservation atomically. Supported restore drops reservations from the copy and rotates its store identity. The Orca worker uses this reservation before sending to the Lead, and still recognizes its existing private journal. A worker can read the pending draft after restart without automatically submitting it. Repeating a committed payload reads back the existing request. This path has been tested through a staged worker and real SQLite, not through the installed desktop.

For a one-shot drain of already verified webhook events, the staged local
worker also accepts `run_local_schedule.py --data <private-dir> --trigger
<trigger> --bot <bot> drain-webhook --limit 10`. The local Human must own that
exact trigger and Bot. The worker opens no listener, reads no signing secret,
uses the actual clock, and reports only the number and statuses of processed
events. Reopening the worker does not create a second Run for a consumed event.
This is not installed ingress or an autonomous network worker.

The local runtime now emits a bounded trace after a task launch, revision,
or Peer Stop receipt. An uncertain adapter result remains unknown. Query with
the exact Run, Task, attempt, generation, and effect ID; a different generation
does not substitute for missing evidence. A failing trace writer cannot change
the durable result or cause replay. These are dispatcher observations, not
provider-turn receipts or native Stop latency measurements.

The Bot memory panel can request the effective view at the end of a chosen UTC
day. Opening a result repeats that date but checks the *current* source grants,
revocation and tombstones. A historical query never restores permission or
expiry. The worker/SQLite fixture sees version 1 before a replacement, version
2 at the current time, and no historical result after revocation. The panel has
not been exercised in an installed Orca window.

Before publishing a restored database, the recovery worker closes out the
SQLite journal, checks the staged database, confirms there are no required
sidecar files, and flushes the staged main file. If any of those steps fails,
no restored file is published. The Linux test reopens the single published
file after a staged WAL write and separately tests a failed flush. This is
not a power-loss guarantee or proof of Windows filesystem behavior.

The browser artifact store now rejects redirected download directories and
non-regular files before reading or writing, and rechecks the file identity
around append and digest verification. Reading a missing artifact no longer
recreates its directory. This covers the managed host-side artifact store;
it does not enable native browser downloads or establish Windows UI behavior.

An MCP server version change requires explicit review of grants even if the
advertised schemas are identical. A changed catalog renders calls queued
under that server's older revision denied; it does not cancel a call
already sent or invalidate an unrelated server's queue. A regrant never
replays an old operation key. This is a local policy-ledger check, not proof
of an installed MCP integration.

Checkpoint capture flushes the database and its checksum manifest before publishing the manifest with a no-replace hard link. Capture and restore reject a missing Run state, journal, or receipt table, or an event or receipt count that disagrees with the committed Run version, with `CHECKPOINT_KERNEL_INTEGRITY`; a matching file checksum alone does not prove journal completeness. Use a local checkpoint volume with hard-link support. A SQLite copy that reaches its 30-second deadline at a backup step reports `CHECKPOINT_COPY_TIMEOUT` without publishing a manifest. If capture fails, the incomplete name stays reserved and is not restorable; after correcting the problem (for example, waiting for heavy writes to end), capture under a new name. This is tested on Linux with a manifest flush failure and a bounded SQLite page limit; it is not installed Windows or power-loss evidence.

The trusted host can edit a Bot's lifetime Run limit with `BotSetBudget`
using the Bot owner's separate `bot.budget@bot/<id>` grant. Supply the current
epoch and the new limit. An actual edit advances the epoch and audits the old
limit, new limit, and consumed count in one transaction. Lowering the limit
does not refund prior Runs or stop active Runs; queued wakes with the old epoch
cannot create another Run. The Orca panel only permits edits to a registered
local Bot, reads back the saved limit, and asks the owner to review stale edits.

Local schedule collection and verified webhook ingress store the target Bot's
epoch with the accepted occurrence. Dispatch uses that stored epoch, not a
fresh lookup as authority. A Bot policy change suppresses an already accepted
occurrence without creating a Run or spending budget. Unbound legacy
occurrences cannot acquire authority merely because a Bot is later created.
This fence does not change how an uncollected calendar tick is evaluated.

Schedule confirmation binds the exact three upcoming UTC occurrences and the
current Bot policy epoch. If either changes before save or retry, the owner
must preview again. Reconfirming an identical existing schedule does not
create a duplicate or change that schedule's generation.

For a dated correction to a private owner note, use the same local command
with a new `--source` and the `revise` operation. Standard input is one JSON
object with `subject`, `content`, `parentSource`, `parentRecord`, and
`effectiveAt` (UTC epoch seconds). The subject must match the original, and
the exact parent must still be an accessible owner note of the same Bot. The
new and old sources need their own worker read grants for as-of comparisons.
Revoking the old source hides its history even in an as-of query; a separately
authorized correction remains visible. This local path does not grant scopes
or pass note text to a provider.

To delete one owner note locally, use `python -m dreaming_slp.memory_admin --data <private-directory>
--bot <bot> --source <owner-note-source> delete --record <exact-record-id>`
with no stdin payload. This removes the text from future reads and records a
durable tombstone that blocks identical re-ingestion. The scope and source
must match; other notes are unaffected. Do not expose an older backup before
applying current tombstones. This is not physical erasure of disk or backups.

The Orca Task graph shows the assigned Run's declared required skill IDs
before dispatch. This is a declaration, not a loaded digest, capability
selection, or proof of a native load. Absent or malformed declarations
display as unverified rather than as an empty list. The native dispatcher
still verifies installed pins and reports mismatches separately.

Successful dispatch saves the exact matched skill IDs and SHA-256 digests with
the attempt's native-binding event, in the same transaction that settles the
effect. The attempt timeline labels these as the adapter's historical readback,
not a current entitlement or a fresh provider check. Unconfirmed dispatch and
older events without recorded digests do not acquire proof retroactively.

From the source checkout or a staged plugin's `runtime` directory, run
`python -m dreaming_slp.skill_import --source-dir <absolute-folder> inspect`
and pass the M11 manifest as UTF-8 JSON on stdin. List both the entry and each
companion in `resources` using exact relative paths. Inspection reports a
package digest without writing the registry. To register that exact edition,
use `register --data <absolute-private-data-dir> --scope <scope>
--expected-digest <inspected-digest>` with the same source and manifest. This
local operator entry point assumes an owner-controlled, static source and
private SQLite directory. It does not follow links, read unlisted files,
install into provider profiles, grant capabilities, or activate a version.
Registration still requires separate review and promotion before use.

Use `skill_import status --data <private-data-dir> --scope <scope>
--expected-digest <digest>` with no source directory or input to read back
an exact registered version. The status distinguishes the stored default
pointer from revocation, checks the stored package graph if not revoked,
and never claims that any provider loaded the skill.

Status reads the existing registry without creating tables or taking a write lock.
Registration pins the selected database before reading source documents and fails if
a restore replaces it before publication. Both commands reject linked database
sidecars. These checks do not activate a skill or install it into a provider.

From the source checkout or staged runtime, `python -m dreaming_slp.quota_preview
--data <private-data-dir> --model <configured-model>` explains the cached quota
policy for explicit local inputs. Pipe a private JSON array on stdin. Each row
has `alias`, `accountId`, `models`, `priority`, `authenticated` and
`excluded`. Use a non-sensitive alias and independently observed login
verdicts; never pass credentials. The result contains only aliases and reasons.
The preview opens an existing compatible quota database read-only. It does
not initialize or upgrade missing or older stores; those return
`QUOTA_STORE_UNAVAILABLE`.
By default it does not account for leases. Pass `--check-reservations` to
read existing local lease and unresolved migration holds for otherwise
eligible accounts in the same quota snapshot. This returns `OBSERVED_ONLY`
or `NO_LEASE_LEDGER`, not an allocation or a guarantee of availability. It
does not return owner, Run, account ID or lease details, refresh quota, switch
accounts, or validate native authentication. It cannot authorize a send.

For the broker's internal `reserve_selection` call, pass the Run generation
from the current Kernel snapshot as `expected_run_generation`. The source
binding instead carries the observed native session epoch. A completed
native move must match that exact source binding before a subsequent
reservation. Reset still requires a fresh eligible quota observation.
Fixture replay of this sequence is not evidence of live failback.

The Orca attempt history displays a point-in-time, identity-free count of
recorded migration outcomes for the selected Run, Task and attempt. A Run
refresh invalidates the previous observation even if no Kernel event was
added. Open the attempt history again for a new reading. A recorded
same-thread outcome is not a provider liveness check or installed proof.

The Orca Run index is a navigation aid, not an authorization source.
The panel reads Run snapshots, goals, and event headers only for the
recorded creator, checked in the same database snapshot. Stop preflight
also uses the creator-scoped snapshot; existing Kernel role checks still
apply when the stop is written. Event bodies stay out of the panel feed.

An Orca Stop or Stop Peer write checks the exact preflight store identity
and recorded creator again inside the write transaction. If a restore
rotates the identity between the read and write, the old request is
rejected even when the Run generation and event sequence are unchanged.
The panel does not receive this private identity value or resend Stop
automatically after a rejected or uncertain result.

Paseo workspace and agent readback compare absolute path spellings. On
Windows, drive-letter case and separator style can differ, but directory
and UNC endpoint case must match the trusted Runbox binding. A
case-sensitive folder must not be mistaken for its neighbor. Dot
segments, device path namespaces and alternate data stream spellings
are not accepted as workspace readback. This comparison does not prove
physical filesystem identity or replace Runbox authority.

Paseo discovery rechecks the exact workspace after the asynchronous
provider response before attributing the result to the Run. Agent
creation uses a fresh readback of the returned handle rather than its
cached metadata. If verification fails after create, a daemon record
may exist: the adapter does not retry, send a prompt, or return a bound
agent from the failed readback.

The standalone staging verifier also requires `--expected-orca-sha`
when given an executable with `--orca`. A missing digest never runs
the CLI. The tool can still check staged bytes without invoking Orca.

A foreground schedule watch binds to the existing data-store identity at
startup and checks it inside each scheduler transaction. A restored or
replaced store stops the watch with `STORE_INSTANCE_CHANGED`, rather
than inheriting its authority from a matching file path. A missing or
unreadable database stops it without creating a replacement. Verify the
isolated store before starting a fresh watch.

The host schedule tick and explicit webhook drain also recheck the
recorded trigger owner, Bot owner, trigger kind, target and generation
inside the collect, claim and wake transactions. A denied transaction
does not advance a cursor, claim an occurrence, or wake a different Bot.
No network or provider operation is performed by these local checks.

The local runtime also supports an asynchronous Supervisor activity adapter. The host configures a trusted principal and a map of asynchronous observers keyed by the registered (host, adapter); a view request may select a Run and Task, not an observer or provider handle. The runtime checks the assigned Supervisor and reads the Task and native binding in one SQLite snapshot, releases the snapshot before the observation, and rechecks both plus the store instance afterwards. Stop or restore during that read cannot turn an old observation into live activity. Without a matching observer, activity is unavailable, not idle. This is a local runtime integration fixture, not an installed Orca panel or provider test.

Lead inbox and Supervisor overview stdio reads open only an existing v2 store. They do not create or migrate a database and do not acquire a writer lock. A subprocess test holds a pending write and verifies both roles see the last committed Run sequence. A separate staged-package test verifies role separation and exact Unicode request paths from the copied runtime; it does not run the installed Orca UI.

Worktree provisioning now reserves a checkout slot before Git creates it. The local Runbox defaults to 32 active or uncertain checkout allocations per managed root, and trusted hosts can set a different bound via `max_active` (1–128; use one policy for each root). Concurrent allocation attempts use a short cross-process reservation guard; a partial setup, dirty checkout, or unverified release still consumes its slot. A verified worktree release frees the checkout slot while preserving data. This is not an OS resource or artifact-storage quota. If a root guard is left after an interruption, reconcile the original owner before clearing it; never clear it based on elapsed time.

A plain Runbox checkout now records a ready phase only after Git checkout and runtime-directory creation. If the host process exits before the final receipt, a trusted host can call `reconcile_prepared_allocation(key, expected_commit)` on the original Runbox. It verifies the same Git registration, clean unchanged commit and runtime directories before publishing the receipt. It does not create a second worktree, reinstall dependencies, replay a restore, remove files or clear a stale operation guard. If interruption happened before the ready receipt, or modified files or an active guard are present, leave the checkout held for manual reconciliation. The Linux subprocess fixture exits after the ready phase and runs a test from the same worktree after recovery; a stop during a real installed dependency installer still needs separate evidence for M05-T03.

When the required-skill check changes after a claim but before any adapter call, the dispatcher can return that exact still-current intent to pending, with a skill-block reason. This does not create a new intent or make anything retryable after the provider may have received it. The claim also stays bound to the store instance through readback. A restored or rotated store does not inherit send, retry, or settlement authority from an earlier claim.

Bot Factory now pins each pending creation to the originating store identity. A
retry or acknowledgement cannot create a Bot in a restored store. Instead the
owner can explicitly reconcile the draft: the panel checks the Bot ID and
original creation fields, shows whether the same Bot survived, and clears only
the local pending draft. An older draft without a store identity also cannot
be replayed. Conflicting or unreadable records remain unresolved. The staged
logic is covered by local worker and SQLite restore fixtures; installed GUI
acceptance remains separate.

Whole-Run Stop is now a distinct confirmation on the selected Run, not a
one-click action on every Run row. Both the worker preflight and the write
use the confirmed store identity, Run generation, and event sequence. A stale
confirmation must be reviewed again; it cannot stop the replacement store or
a later state of the Run. Pending provider acknowledgement is not shown as
stopped. The local tests exercise rotated-store readback and a neighboring Run;
native stop delivery and installed GUI checks are still separate.

Run Factory creation now reserves a single draft bound to the original database.
A retry writes only to that database, even if the previous commit returned no
reply. After a restore, an explicit reconciliation reads the original creation
receipt and exact owner/goal/role fields: it can index a surviving Run, or drop
an absent draft without creating anything. The local restore fixture verifies
both outcomes, an unbound older draft and a conflict. It is not installed Orca
evidence.

The selected Run's Runbox panel can now check the requested isolation tier. The
current backend supports only worktrees; process, WSL2, container, VM and
remote requests are rejected without silently downgrading. The supported
check only observes the host-configured separate directories, Git repo root
and existing HEAD. A verified layout is not a sandbox, free-capacity claim,
allocation or workload test. Paths never leave the host, and readback uses the
owner, store identity and current Run sequence.

A local schedule preview is now bound to the database identity as well as the
Bot, generation, rule, and next occurrences. After a restore, the old
confirmation cannot save a new schedule even if all visible fields match.
Pause/resume from Bot Factory also checks the store identity and exact trigger
generation in the write transaction. A new preview or schedule read is required
after restore; no stale UI action wakes a Run.

The MCP permission panel now binds both viewing and revoking a grant to the
selected Run's database identity. A restored database cannot inherit the old
confirmation when the task and grant revisions happen to match. Reading an
empty permission list does not initialize MCP tables or take a writer lock.
Confirmed revocation still cancels only queued calls; it does not assert that
an in-flight call was stopped.

The attempt timeline now compares the exact Handback, Review, and AcceptTask
receipts for that attempt. It reports matching content, a legacy review without
a digest, or conflicting evidence without exposing the digests or findings in
the panel. A ledger match is not a quality judgment or installed acceptance.
The read also rejects a stale database selection; a local test injects a digest
mismatch and verifies that it cannot be shown as matching evidence.

The panel remembers the last Run explicitly opened in this Orca profile. On
reopen it only reads that indexed, owner-visible Run in the same database; it
does not create a Run, attach a live session, or fall back to a different Run.
A restored store requires an explicit selection. The preference is shared
within the Orca profile, not a mapping from chat windows to Run identities.

The account policy preview now distinguishes the evaluation time from the
original quota observation. For an eligible account the cached freshness
bound ends at the earlier of the observation TTL and the first known reset;
it does not imply a reservation or live account eligibility. Held or stale
accounts receive no freshness bound. An unverified or changed account ID
never inherits the timestamp of the old account's cached quota.

Runbox Git operations use the original commit objects even when the repository has local `git replace` refs. The backend does not modify those refs or change how a separately launched Git command interprets them.

The local runtime now classifies exact Peer Stop confirmations separately from launch effects. An unverified stop remains a trace with unknown outcome, not a confirmed stop. Neither trace measures user-to-provider stop latency; the latency remains unknown.

Run Stop and Peer Stop pin the original database at claim time. A restore detected before handoff or during registered target resolution blocks dispatch; an ACK arriving after restore cannot complete that claim in the replacement. This does not undo a native Stop already sent before the restore.

Bot history pagination and the selected Run summary stay bound to the database shown in the Bot panel. The history and its schedule summaries must share that database identity. After restore, reopen Bot history before using its Run links or history cursor.

Runbox snapshots and restores reject a mix of canonically equivalent Unicode spellings, including directory prefixes. Non-conflicting Vietnamese names keep their original spelling; the check never rewrites a filename.

Paseo send refreshes the exact workspace before reading the agent's current native thread. A send error or lost daemon/authorization after handoff is an uncertain outcome with no automatic retry and no raw provider error. A daemon ACK still does not verify a provider turn.

An account migration's read-only reconciliation proof is pinned to the database and exact fenced request seen before consulting the adapter. A late result after restore cannot clear the new database's fence, even at equal Run/attempt IDs. This is a local fixture, not live account migration proof.

Bot history and its schedule summaries now use one committed, read-only SQLite snapshot. A scheduler write already in progress does not force the Orca history view to acquire a writer lock. An uninitialized scheduler stays uninitialized on read; an incomplete schedule schema is reported instead of being silently repaired.

Quota is labeled incomplete when only one fresh window is known. The observed number and time remain visible, but neither a direct receipt nor the cache planner can select that account until both windows are confirmed. No login, provider request, refresh or switching is performed by this read.

Runbox File Changes checks that Git's effective worktree root is the assigned
checkout, in addition to its shared Git directory and registration. It repeats
the allocation check after collecting statuses; a mismatch suppresses the whole
result. A local worktree setting that points at a different checkout makes
retention unverified as well. These readbacks are advisory, not an atomic
filesystem snapshot or an installed panel check.

Fixture evidence for M05 reports each Runbox row's own portable control.
An unrelated optional Windows filesystem test cannot suppress all five rows.
A missing, skipped, incomplete, or unexpectedly broad test selection cannot
produce a passing observation. The full Runbox suite still runs separately, and
these observations do not change installed acceptance.

The local browser host can read the recorded controller for an already bound
Run and tab without taking the SQLite writer lock. It matches the current
profile and input lease and the host-owned native target, withholds status
from an unrelated Run or principal, and returns no target ID, owner ID, URL,
or profile path. Reading does not launch or interact with the browser. This
is bookkeeping for takeover and return, not native browser liveness or
installed GUI evidence.

The trusted host can now replace a Run's Supervisor. The owner must name
the current and replacement Supervisor and give a reason. The command pins
the database instance and Run version, refuses conflicts with Lead, Peer or
Reviewer, and records who changed the role and when. It does not launch a
new agent or change tasks, worktrees, or provider bindings. An old
Supervisor's in-progress view is discarded even if they are reappointed
while the provider read is outstanding. Currently this is a host bridge
command, not a panel action or installed workflow.

The Run owner's panel now offers the latest ten recorded Supervisor handovers
for the exact selected snapshot, including the reason and time. It rejects
late, restored-store, or unrelated-Run readbacks and does not expose a
handover write button. A stand-in Orca host exercises the packaged worker's
routing; installed panel acceptance is still separate.

The in-process runtime can observe committed Task reviews, including failed
checks, against the exact Run, generation, task, and attempt. A cached receipt
or externally managed transaction does not emit a review observation.
Artifact access gates the private reviewed digest and the sanitized export
pseudonymizes it. This is partial process-local telemetry, not an installed
Orca panel integration or product acceptance result.


The owner-only Attempt Timeline shows the reviewed content SHA-256
when the durable receipts match for that attempt. A missing, legacy
or conflicting binding has no digest in the panel. This identifies the
reviewed handback, not the current Git checkout or release candidate.


An MCP write recovery worker records the store identity before independently
reading the effect at its target. Reconciliation refuses a receipt observed
before a database restore, even when the copied call identifier is unchanged.
A fresh observation in the replacement store may reconcile that write. This
does not retry the tool, renew grants, or treat an interrupted read as a write.


Paseo activity drops an earlier queue count if the same native session changed
status or active turn while that queue was being read. The latest activity can
still be shown, but the queue is unverified for that observation. It is not a
guarantee that the queue and runtime were read atomically.
