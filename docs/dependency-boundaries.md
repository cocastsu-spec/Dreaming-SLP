# Dependency boundaries

The product checkout does not vendor stores, account credentials, browser profiles, transcripts, or upstream application binaries. Source and generated staging trees are separate.

| Integration | What is in this checkout | Host requirement and proof |
|---|---|---|
| Orca | Original component panel, worker and explicit staged manifest | Obtain approved installation in a clean profile; an official CLI component preview validates rendering only. |
| Paseo | Original adapter using documented local CLI and optional public SDK | Trusted host configures a loopback daemon and explicit provider/mode allowlist. A Paseo agent ID is never treated as a provider thread ID. |
| Cockpit Tools | Original, read-only quota mapping based on public protocol documentation | Compatible separately installed Cockpit CLI/app and account observation. This checkout neither redistributes Cockpit code nor changes the OS default account. |

| T3 Code | Local host/pair/route authority model and a read-only parser for a documented T3 local CLI export | A separately authenticated host adapter must prove its real route, same target and native Stop. No T3 command, pairing or control is invoked by the parser. |
| ACP / MCP | Original bounded local stdio adapters | Approved executables with a separately enforced host sandbox. A protocol adapter is not a process sandbox. |
| Playwright | Optional host adapter | Approved Playwright runtime and sandbox-capable Chromium; no private credentials inherited from public artifacts. |
| Legacy SLP 1.3.0 | Design and runtime comparison baseline only | Keep ownership, profile scopes, and private data separate. No legacy archive is part of the public source. |

The Cockpit adapter reads cached quota only, through the same-user Cockpit desktop host with a compatible automation protocol and matching profile. It uses the exact configured account ID, as in the [pinned CLI documentation](https://github.com/jlcodes99/cockpit-tools/blob/cb3ba41e28a6f113e59d873c8fec7b248fbffee7/README.en.md#cockpit-cli). The response must attest the Codex platform and the account ID before any numbers are accepted. The [pinned desktop serializer](https://github.com/jlcodes99/cockpit-tools/blob/cb3ba41e28a6f113e59d873c8fec7b248fbffee7/src-tauri/src/modules/automation/quotas.rs) supplies the provider capture time as `updatedAt`; reading a cache never advances it. Hourly and weekly windows are independently optional, and a reset time only signals when to refresh. A standalone CLI list or a local fixture does not prove access to the desktop quota endpoint.

For the local Orca panel, a trusted host may persist a `QuotaReceipt` via `QuotaCache.record` under `quota.write@quota/human`. Supply a non-sensitive, stable display alias for each account; no raw account ID, token, or path is stored. The panel reads only its own cached summary through `quota.read@quota/human`. This is not a vendor refresh, account-selection policy, or migration action. Older responses cannot overwrite newer observations; a failed live read never makes an older value look current.

From the staged package, the same-user operator can run a one-shot cached read with an independently approved Cockpit CLI. The equivalent source-checkout path is `scripts/read_local_quota.py`.

```text
python -B -E -s -X utf8 runtime/scripts/read_local_quota.py --data "<absolute SLP data directory>" --cockpit "<absolute Cockpit CLI binary>" --home "<absolute same-user home>" --alias work
```

Supply one exact account ID as ASCII on standard input from a private source, with an optional LF or CRLF. Do not put the ID on the operator command line or reuse an alias for a different account. The vendor subprocess receives the account ID as required by its CLI. An existing isolated SLP database is required. The command records only a fresh source observation for the local human panel; wrong-account, unavailable, stale and older observations leave the previous snapshot alone. If data was restored during the probe, discard that result and start a fresh read. This does not activate refresh, account switching, a background service, or a panel write endpoint.

A maintainer should record exact upstream release, declared license, immutable artifact digest, and the verified fixture/live boundary for any vendor binary later added to a distribution. No license change for this checkout is implied by using a documented external protocol.
Provider account reservations are local SQLite leases, not proof of login or quota. Release requires the receipt for that particular acquisition and the same holder, Run and native binding. An older receipt cannot release a replacement lease even when it is reacquired by the same holder. Legacy rows without receipts remain exclusive until their original expiration.

Use the reserved migration path when integrating a provider: begin with the exact target receipt and recheck it when attesting completion. The lease uses the Kernel Run generation, which is distinct from the provider session epoch. A lease that expired or was replaced after beginning cannot authorize the old move. The unreserved path still supports existing simulations and is not live-provider acceptance.

A trusted Runbox host can inspect one registered allocation with `Runbox.changes(worktree_ref)`. It reports committed changes between the pinned allocation base and HEAD separately from staged, unstaged and non-ignored untracked changes. It does not read a repository's default checkout as a substitute, return patches or file contents, or certify which process authored a change. Renames are reported as add/delete. The trusted in-process bridge can accept a Run ID and Task ID with the exact `WorktreeChanges` grant. It resolves the registered worktree from Kernel state and rechecks the Run generation and sequence after the Git read. Only the Run creator or Lead with that grant may read; the request cannot supply a filesystem path or worktree override. The local panel can use this read-only view only when its trusted worker starts with both `DREAMING_SLP_RUNBOX_REPO` and `DREAMING_SLP_RUNBOX_ROOT` set to existing, resolved absolute directories. Leave both unset to disable it. The panel does not save the list; filenames can be private. The observation is advisory while writes are in progress, not a consistent checkpoint or an installation verdict.

Runbox test execution requires matching Git registration and existing private runtime and temp directories. Allocation retry does not recreate missing runtime directories. Clean release retains runtime data and a local receipt, so an exact retry after restart does not repeat deletion. An interrupted release blocks new execution and removal until reconciliation, and a reappearing checkout is never removed from a cached receipt. This is worktree lifecycle handling, not process-tree cancellation or an OS sandbox.

A trusted Runbox host can use `reconcile_release(key)` to finish an interrupted receipt only when the exclusive operation guard can be acquired, the stored receipt exactly matches that allocation, and both the checkout path and its Git worktree registration are absent. It never retries a Git removal or prunes a registration. If either remains or the receipt is invalid, the allocation stays fenced. A guard left by a crashed process is not cleared by this method. Runtime data is not deleted.

The local remote authority model supports session-only pairing for one exact Run via `Remote.pair(..., run=run_id)`. The same device cannot attach to another Run on the same host via a different route, and a Run-scoped pair cannot hold desktop-screen rights. Re-pairing to another Run invalidates old connections and denies unclaimed Stops; an in-flight Stop remains subject to exact host readback. Omitting `run` on an existing pair preserves its scope. Legacy host-wide pairs retain prior authority; explicitly passing `run=None` selects host-wide authority and is an administrator operation. These are persisted fixture guarantees, not a T3 connection, native Stop, or desktop effect.

Checkpoint restore does not transfer remote authority: in the restored database, old pairings and leases are inactive, route health and focus must be observed again, and a trusted host must republish a live target before attach. Old pending Stops cannot run. Uncertain Stops remain available for host review, but their copied claim cannot be used to dispatch or acknowledge an effect. This does not revoke the device, stop a session, or modify any pairing or route on the original host.

Browser download storage marks an existing download interrupted if its managed partial file diverges from the committed byte count or publication fails. The receipt keeps the last verified byte count and exposes no artifact, even if an interrupted publication left a file on disk. Do not reuse that ID or remove unclear files automatically; start a new explicitly authorized download. This verifies local storage behavior, not native browser download events or installed recovery.

SQLite checkpoint restore does not copy browser profile data or the browser download directory. Copied profile IDs cannot be opened; create a new scoped profile and authorize it independently. Old tab leases are stale, partial downloads are interrupted, and completed download rows keep their historical metadata but are unavailable as artifacts after restore. A restored service never reads the original profile or download bytes, even if configured with the same storage root. Original live contexts are unchanged. Playwright's [persistent context storage](https://playwright.dev/docs/api/class-browsertype#browser-type-launch-persistent-context) and [context-managed downloads](https://playwright.dev/docs/api/class-download) are separate from the application database.

On checkpoint restore, connector grants are disabled and their old vault references are removed from the restored active ledger. The owner must explicitly authorize new references. A queued permit is bound to the issuing store instance, even when a restored and original grant reach the same epoch. This is not secure erasure of the original checkpoint, not a vault restore, and not an external OAuth or connector call.

### Account lease clock boundary

An active reservation is bounded by its persisted issue time (inclusive)
and expiry (exclusive). Renewal rotates the receipt and records a new issue
time. After upgrade, an earlier lease with no stored issue time keeps its
slot until the prior expiry, but cannot authorize use or renewal. A fresh
exact lease can then be issued. This protects the pre-issuance boundary; it
is not an authority to assume quota recovered after a clock or reset event.

### Local Orca Lead pane binding

`OrcaLaunchRegistry` is an in-process boundary for a trusted Orca launch
adapter, not a provider-thread alias or panel registration API. A record is
bound to an exact Run generation, Lead, local runtime instance, workspace,
terminal and Orca session. Only the Run owner can resolve the current record;
retired identities cannot be reused within that runtime, and a restored
database cannot reactivate an old record. The default packaged worker has no trusted
production source for these receipts. A configured host can offer a focus
button only after exact pane binding. Workspace readback does not establish
which pane has keyboard focus.

The companion `readLeadLaunch` helper accepts only a terminal ID obtained
from the exact persisted `agent.launch` acknowledgement. It verifies the
registered local project/worktree and one unambiguous matching Orca agent
session using explicit host reads. It does not start an agent, search for
a replacement after a lost acknowledgement, or accept path-shaped legacy
workspace IDs. An authenticated, stable Orca runtime identity and the
durable launch acknowledgement are still prerequisites for production wiring.

The trusted host can independently map a registered Runbox checkout into
Orca with `resolveLocalLeadWorkspace`. It requires canonical existing local
repository and worktree paths; only complete Orca project/workspace inventories
and exact unambiguous paths and IDs match. This returns opaque IDs only and
does not register, open or launch anything. The caller must independently
verify the Runbox registration, current Run selection and Orca runtime, and
recheck them before using the mapping. An injected host can supply
`runbox: {repo, worktree}` in its Lead authority so each control read checks
this mapping against its trusted plan. Removing or changing either path
invalidates a prepared control. The default plugin supplies no authority.

The in-process launch journal reserves one send decision before I/O. If the
process dies before a terminal ID is committed, reopening the journal reports
an unknown send; it does not issue a second permission to send or scan for
an apparent replacement. A late exact acknowledgement can be retained but
cannot give a stopped or restored Run control of that terminal. This journal
does not call Orca or enable any native launch capability by itself.

The staged optional `launchLeadOnce` adapter joins those pieces through a
trusted host planner and local journal. It sends only an explicit local
workspace ID and Orca agent name. It does not send a prompt, run on a timer,
grant capabilities, or reuse an acknowledgement from another runtime. With
an existing acknowledged terminal it can corroborate that exact pane after
restart without calling the launch API again. An explicitly configured trusted
host can expose a two-step panel action: verify the planned Lead for the selected
Run, then confirm a single-use offer with the same store and sequence. The
panel never supplies native identities. The normal packaged worker still has
no trusted runtime authority or launch grant, so it cannot launch by default.

A cached Cockpit alias is bound to one verified account in a local store
instance. The cache persists a store-specific pseudonym, not the account
ID, and refuses to attach the same account to multiple aliases. Legacy
unbound and restored observations cannot supply quota window values until
the trusted operator reads the account again. This is not a live refresh
or a migration decision.

When a local operator check for a previously bound account fails, the panel
marks that failure separately and preserves the source timestamp of the
last known observation. A late check must not overwrite a more recent
confirmation, a failure cannot create or rebind an account row, and the
cached numbers are never presented as the latest check's result.

The trusted quota policy preview requires an exact bound local account, a
separate login verdict, both quota windows and a confirmed recent capture.
The reset time is a recheck signal, not extra quota. Exclusions, missing
model support and reserved aliases remain ineligible. Its result lists
aliases and reasons only; the preview does not acquire a lease, authorize
migration or change accounts.

A trusted local owner policy can also make a reservation in the same
SQLite transaction that reads quota and verifies the current Kernel
assignment. Only the local human quota namespace supplies reservable
account aliases. One alternate slot can be reserved per assignment; an
existing slot is replayed only if it still qualifies. Active or uncertain
dispatch for that assignment blocks preparation. Reservation does not
freeze future dispatch, authorize a provider turn, or change login state;
the migration controller still owns those checks and actions.

When a lease-backed migration is pending or unresolved, the dispatcher
holds native work for that exact Task and Peer; the Lead cannot start a
revision for that assignment during the hold. An in-flight or uncertain
native effect prevents creating the migration. The hold does not affect
Stop or unrelated assignments. A logical-only result stays held pending
explicit session handoff; it is not permission to reuse the old thread.
These guards do not implement or verify a live vendor account switch.

For Codex quota recovery, only a full `account/rateLimits/read` reply from the
same App Server process and outstanding request can provide the backend
`ordinaryUsageAllowed` verdict. The host must bind that read to the verified
account and active lease. A restarted process can reuse the same numeric
request ID; it cannot finish the previous process's pending read. Sparse
notifications and elapsed reset clocks only trigger a new read. The pinned
`0.172.0-alpha.2` schemas can be inspected with
`codex app-server generate-json-schema --out <isolated-directory>` without
account access. Schema or fixture checks do not verify live usage or wake a
native Peer.

The credential-free Codex diagnostics first verify the App Server's reported
home matches the disposable profile. That profile uses file-only credential
storage, and a local `account/read` with `refreshToken: false` must confirm
that no account is present before a read-only ephemeral thread is attempted.
A wrong home, an unexpected account, or an inconclusive reply stops the probe.
The panel separates this empty-profile check from authentication of a real
account. The probe does not log in, run a turn, or verify continuation.

The optional Codex model/effort panel reads only the offline catalog from a
verified empty profile with the configured exact Codex version. It does not
read hidden models, use a partial page, expose provider descriptions, select
a fallback effort, run a model, or attest that an account can use a model.
This catalog is a candidate chooser input, not saved role configuration,
an assignment, or proof of the model that actually ran.

A Run owner can save an explicit Codex model/effort request separately for
Lead, Supervisor, and Peer. The bridge checks current store identity, Run
generation and role revision before the host's pinned offline catalog read
and again at commit. Unknown or unsupported options leave the old value
untouched. Saved requests never reconfigure an active Agent, and the
effective model remains unknown until a native launch supplies evidence.

A saved Peer preference applies to a new launch request only. Without a
trusted profile-aware host adapter the dispatcher holds that launch rather
than silently running the default. The owner can explicitly clear a
preference, with the same revision fence, without a provider lookup.
A supported adapter must verify native entitlement and return a matching
configuration readback with the exact new binding. The attempt timeline
can show that configuration; it is not proof of the model used in a turn.
A later edit never changes a running thread or a revision of that thread.

Paseo's pinned protocol exposes `runtimeInfo.model` and
`runtimeInfo.thinkingOptionId` as optional. A host with an already verified
Codex session can ask for an exact configuration comparison. The runtime
session ID must match the bound native thread, and agent-level choice fields
are not proof. For host bindings with an explicit configuration pin, an
unknown or mismatched runtime comparison blocks send. This remains daemon
readback, not a turn model, account entitlement or a new native launch path.

The Bot memory panel compares visible alternate notes for the opened record's
scope, subject and kind at the same requested date. Every comparison checks
the Bot owner, current source grants, expiry and tombstones again. It shows
at most ten distinct alternatives with source aliases and version numbers,
not private paths or counts of hidden content. Those notes are data, not
instructions or an automated decision about which source is correct.

Bot memory correction is off unless the trusted host configures
the Orca plugin settings `botMemoryManage` for that exact Bot and
`botMemoryCorrectionSource` for a verified local source
already in that Bot's authorized source list. Restart the plugin worker after changing
these settings. By default both settings are empty. The panel cannot supply the
source or change permissions. A correction creates a new linked version
and retains the old note, its source and its effective history. Changing
either source, restoring the store or superseding the note invalidates a
stale correction. New text is still untrusted data, not executable policy.

The Task graph can inspect metadata for required skills with
`DREAMING_SLP_SKILL_SCOPES`, a trusted host JSON map from exact Run IDs to
approved registry scopes. It distinguishes pinned versions, unpinned
defaults, revocation, missing packages and an unavailable registry. The
panel cannot supply a registry scope, load files, invoke skills, or prove
artifact integrity. It binds the read to the Run owner, store instance,
sequence, generation and exact Task attempt.

An explicit package check can hash one exact pinned skill and its bounded
dependency graph. It returns a digest result and declared runtime
compatibility without exporting bytes, staging files, or granting load
permission. A package or dependency changed after pin is not accepted.
The runtime still must recheck integrity and authorization at dispatch.

A connector permit now also pins an existing open Run and its generation.
The local boundary rechecks that Run before accessing the vault, before any
refresh after an expired read, and immediately before the trusted send callback.
Stop blocks new queues and old permits without requiring a separate connector
revocation. It cannot retract a request the callback already handed off.
The verification uses local injected callbacks; it is not an OAuth login or
live connector dispatch test.

For MCP calls scoped to a Run, tool registration and grants cannot start
work without an existing open Run. The local transport checks the Run before
asking for its catalog and rechecks before claiming the operation. A Stop
during catalog review denies dispatch; after a claim, a late successful
reply is recorded without retaining its payload if the Run has closed.
This does not cancel a call already handed to a provider or claim it had no effect.

### Host-only plugin MCP controls

The local stdio bridge accepts `PluginStatus`, `PluginMcpBind`,
`PluginDisable` and `PluginRemove` on `plugin/<id>` for an existing store. The trusted host
supplies the principal and its scoped grants outside request JSON. Binding
also requires plugin attestation and MCP management rights for the exact
Run, along with the current plugin epoch and server catalog revision.
Disable requires management rights for every affected scope. Each operation
rechecks the store instance; moving or restoring the store does not silently
retarget the request. These operations are not exposed to the Orca panel's
ordinary grant map.

Removal requires an inactive plugin and explicit `retention: "retain"`.
It clears staged activation without deleting user data or its namespace
reservation. Reinstalling the same ID still requires an explicit prepare and
retains the previous schema and epoch checks.

`PluginReadiness` projects active and staged dependencies independently.
It reports the directly declared dependency when any link in its chain
is unavailable. A registry-ready result is not a backend probe.

`PluginPrepare` and `PluginActivate` are the matching trusted-host
registration steps, not panel actions. The manifest ID must equal the
authorized plugin stream. Activation requires management and attestation
for that exact stream, an already staged digest, the current epoch and
the explicit approved grants. It does not accept a migration attestation
or run plugin code; a host needing a reviewed data migration uses the
separate registry migration guard.
