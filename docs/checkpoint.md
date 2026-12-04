# Implementation evidence and remaining gates

This is a Linux development checkpoint, not an installed release. Do not infer that the 89 acceptance IDs passed from the count of the development tests.

| Spec area | Implementation currently checked | Not yet verified |
|---|---|---|
| M01–M02 | SQLite task ownership, dependency gating, digests, same-engineer rework, Stop fences; Orca Run/Bot worker fixtures and activity projection | Native GUI task dispatch and reviewer turn, active provider motion, multi-lead load and keyboard acceptance |
| M03–M04 | Local Codex App Server initialize; typed native identity/account continuity + negative controls; quota and lease fixtures | Ephemeral native turn, Paseo native provider bindings, Cockpit observations and live GUI failover/failback |
| M05 | Real Git worktrees isolated by directory/data/temp, full-SHA pin, dirty preservation, and a bounded ordinary-file snapshot | Container/VM/remote native backends and installed restore acceptance |
| M06, M12 | Transactional schedule → Bot → one Kernel Run; budgets, pause, local signed-hook and DST/missed tick tests; Bot Factory worker fixture | Hosted ingress, configured provider turn or installed end-to-end |
| M07 | Durable namespace/grant/call records; two real local stdio MCP processes and lost-ACK negative control | External transports and OAuth, host/provider UI path, verified remote cancellation |
| M08–M09 | Browser scope/takeover/download policy; remote pair grants, route model, stable target and input fence fixtures | Persistent live Chromium contexts; live T3 routes, desktop screen/input, host Stop readback |
| M10–M11 | Scoped/versioned memory and tombstones; pinned skills, reviewed promotion, runtime/resource integrity | Installed Bot/provider lifecycle and native skill load conformance |
| M13–M14 | Durable claim and uncertainty discipline; bounded telemetry and negative oracles | Cross-process crash cutovers with live effects and packaged soak tests |
| Plugin, ACP, A2A | Local registry cutover/rollback, ACP v1 stdio fixture, idempotent A2A handback into Kernel, credential epoch and redaction fixtures | Live plugin migrations, ACP providers, external A2A endpoint transport and OAuth |

## Host checks

- Verified the official Linux Orca 1.4.290 distribution SHA-256 and extracted it into an isolated test directory. Its CLI accepted the Dreaming-SLP manifest and rendered the Orca component tree with no reported renderer issues in the CLI stand-in host. This is not installed Desktop evidence.
- A loopback-only headless startup did not return a ready runtime from the CLI status path. The isolated Xorg test could not establish a listening socket. Neither was counted as a GUI pass. No change was made to OS sandbox settings.
- The Chromium launcher in the Linux environment did not resolve an installed Chromium binary. Browser policy tests still ran; live cookie isolation remains unverified.
- GitHub CLI authentication is absent on the Linux host. The public repo is not initialized here; the first push should target only the dedicated branch. Never put credentials or raw local receipts in the Git history.
- Windows build and clean-profile acceptance remain required. UTC scheduling is built in; install IANA timezone data for DST/local-zone tests on Windows where not already available.

## Reproducible local checks

    python -m unittest discover -s tests -v
    node --test tests-js/*.test.mjs

For a trusted local test of the Orca component tree, use `orca-ide plugin validate orca` and the official CLI's `plugin check` on the checkout. The latter uses a stand-in host and must not be used with untrusted plugins. Capture only sanitized result summaries.

Paseo CLI diagnostics and launch receipts are mapped to upstream revision `b31565fbf7802a7244b52ac8602ae2046c4a445f`. Their tests use a local fake CLI response; no installed Paseo daemon was used, and a Paseo agent identifier is not a native provider thread receipt.

## Latest cross-module checks

- The review/failover fixture exercises the real Kernel and migration database across rejected artifact, same-Peer revision, migration readback, and final review. A callback from the old attempt now fences even if it returns the original thread ID. No real account was used.
- Cockpit interoperability uses read-only `account quota ... --json`, checked against public documentation at `cb3ba41e28a6f113e59d873c8fec7b248fbffee7` and a local child fixture. Unconfirmed freshness or a depleted window cannot trigger launch. No Cockpit credential, switch, or copied implementation is included.
- The Linux sandbox rejected AF_UNIX socket creation with EPERM while TCP loopback bind succeeded. Native Orca Desktop and Codex ephemeral gates still require a compatible authorized test host. No security controls were disabled to obtain passing results.

For an installed host preflight, run `python scripts/native_preflight.py` (passing `--orca` with an absolute executable path if not on PATH). The report distinguishes absent programs, loopback/Unix socket availability, a validated manifest, and an unverified release. Program presence alone is not proof that the executable can start.

- The local Playwright transport now supports bounded, policy-checked actions in a persistent profile, with Chromium's sandbox required. The executable must be configured by the host and the transport defaults to off. Injected driver tests do not prove real cookie isolation or actual Chromium launch; POST, WebSockets and native downloads remain outside this transport.
- The worker now submits a durable human Task request with its literal source path and a stable retry key. Only the assigned Lead may turn it into a schedulable Task; the worker fixture proves a request is not itself a dispatch.
- Windows has a staging-only validator in `scripts/stage_orca_windows.ps1`; run on the isolated Windows checkout and retain its JSON receipt separately from native desktop acceptance.

The integrated portable E05 slice now traces a scheduled wake through one Run, source ACL filtering, an evaluated pinned skill, namespaced MCP selection, and digest-based local review. It deliberately uses a fixture provider and no real browser. The product E05 remains NOT_RUN.

- A read-only preflight inspects isolated copies of the legacy `.slp/tasks.json` and `run-state.json` formats, checks graph and artifact presence, and emits redacted counts and digests. It neither migrates production data nor certifies reopening 1.3.0 on Windows.
- Repeating a Git worktree allocation with the same owner key and base now returns the same registered checkout without discarding uncommitted edits. An incomplete allocation or conflicting key fails closed for reconciliation.

- A revision claimed by the native dispatcher is now pinned to the previous registered host, adapter, agent, provider thread and worktree. The adapter receives the reviewer finding IDs and the previous/next attempt numbers; a foreign or missing binding never advances the Kernel. This is a portable dispatcher test, not a live Paseo or Codex turn.
- The registered-handle Run Stop path requires every assignment to be resolved and exact current-fence quiescence readback for every native handle. A revision fenced before send can reuse the prior handle; a revision claimed during Stop remains uncertain. These dispatcher checks are not real provider cancellation receipts.
- The optional Paseo client is pinned with npm integrity hashes. On Linux or Windows, `npm --prefix orca ci --ignore-scripts` installs the SDK locally. With an authorized native daemon already listening, `node scripts/probe_paseo.mjs ws://127.0.0.1:PORT/ws` verifies its local connection without launching agents or sending prompts. The diagnostic provides no credentials, never accepts a public endpoint, and reports transport separately from provider auth and inference. It is not an installer or an acceptance gate.
  The official 0.19.1 SDK connected to an isolated official 0.19.1 daemon on Linux after its WebSocket endpoint finished starting. Relay was disabled and the profile was fresh. No provider authentication or turn was attempted; the daemon separately reported that its terminal worker could not start under the sandbox.
- The SDK adapter verifies the connected daemon identity and exact workspace before creating a handle or sending a turn; a changed connection fails closed. The actual Paseo 0.19.1 daemon read back an isolated temporary Git workspace, and the negative check rejected a different host identifier. No agent or provider turn was created by this check.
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

SQLite checkpoint capture and restore now verify embedded A2A handback artifacts against the committed evidence IDs and manifest digest. Restore refuses a missing or changed artifact before publishing the destination, even if the overall backup file checksum matches. An isolated version-1 database was copied, migrated to version 2, and checked for the rebuilt worktree ownership and unchanged artifact bytes; the original stayed at version 1. This does not validate external file trees, installed recovery, or older product formats.

The local schedule CLI now supports `preview` without a database, and `status`, `pause --generation N`, and `resume --generation N` for an existing local schedule. It rejects the wrong Bot before advancing a cursor or claiming work. A stale pause/resume cannot override a newer change; missed deliveries from a paused generation stay fenced after resume. These CLI operations are for the explicitly isolated local database, not a hosted timer or signed-in provider runner.

The Orca Bot Factory reads up to 30 schedules owned by the same Bot owner, showing paused state or the next calendar time in the schedule's own timezone. It excludes webhooks, credential references and other owners' schedules. The worker contract test exercises the Python subprocess and real SQLite data; seeing a projected time does not mean a timer or provider is running, or that this UI has been tried in installed Orca.

The packaged-worker smoke test imports the staged Node entry, starts only its copied Python runtime with a separate empty data directory, then creates and reopens an isolated Run. It is included in the Windows staging wrapper and Linux CI, and tests non-ASCII package and data paths. It uses a stand-in Orca API, so it does not prove native plugin registration, GUI, or provider behavior.

The local MCP refresh path reads the catalog from an explicitly trusted stdio connection only after its announced version matches the configured version. Publishing the result uses a catalog revision check; a slow refresh cannot undo a disable or a newer catalog decision. Dispatch refuses a different announced version before claiming the call. The version is an observed compatibility check, not cryptographic server identity. Coverage uses real fixture subprocesses and does not verify remote MCP or OAuth.

Oversized MCP output is omitted by default. An explicitly configured local host can opt in to storing results up to 80 KiB outside the inline response, capped at 64 results or 1 MiB per scope. The caller needs the original live invocation grant and a separate artifact grant to fetch content. References stop resolving after 24 hours, and expired rows are pruned on the next eligible write in that scope. This is not secure deletion or an external storage service. Cancel-pending calls and revoked grants cannot start new artifact retention. The fixture confirmed one stdio invocation, scoped reads, expiry, tamper detection, and omission beyond the ceiling; installed and remote MCP acceptance are still open.

SQLite restore applies current memory source authority and tombstones before publishing the isolated copy. An older backup cannot re-enable a currently disabled source. If current authority for a source is missing, its historic records remain private; a conflicting scope or older authority revision blocks publication. Stored history keeps its original provenance, and the original database is not modified. This check covers memory sources, not vendor credentials or live provider permissions.

A trusted runtime adapter can stage a pinned document-only skill in a fresh private scratch directory. The handoff preserves entry and dependency paths and exact UTF-8 resource bytes, rejects scripts, ambiguous filenames, wrong bindings and revoked versions, and removes the scratch copy after use. Two child fixture readers resolved the same relative resource through different runtime bindings. Neither native Codex nor Pi loaded the skill in an installed session.
