# Windows staging and acceptance

**Evidence status:** The Windows staging wrapper and subprocess checks are separate from installed acceptance. The evidence below does not certify a clean Orca GUI installation, native provider start, Windows permission flow, remote handset route, account failover or real desktop input. The only allowable status for those cases until Windows evidence is captured is NOT_RUN (or BLOCKED when the actual prerequisite is missing).

## Profile-free Windows check

If the GitHub branch is not yet available, restore a verified private handoff into
a new checkout. Use the trusted recovery script and the separately recorded SHA-256
of the inner `history.bundle` (not the outer ZIP hash), plus the full candidate Git SHA:

```powershell
python -I -B .\scripts\recover_candidate.py --bundle 'D:\Handoff\history.bundle' --destination 'D:\DSLPCandidate' --candidate '<full Git SHA>' --bundle-sha256 '<history.bundle SHA-256>'
```

The destination must not exist. The command checks the hash and sole branch tip
before importing, then checks out only `dots/cross-platform` and confirms the clean
candidate. It does not use GitHub, configure a remote, or touch another checkout.
An interrupted import leaves the new directory for inspection. Use a different new
path for a retry. This does not count as a Windows install or a successful push.

On a Windows test machine with PowerShell 7.2+, Python 3.12+, Node 22+ and Git, start in a clean Git checkout of the exact candidate. Use normal user privileges. Do not install Orca, a provider, or dependencies over the production user's setup. The script has no installer or login commands.

```powershell
$receipt = & pwsh -NoProfile -NonInteractive -File .\scripts\stage_orca_windows.ps1
$code = $LASTEXITCODE
$receiptPath = Join-Path $env:TEMP ("DreamingSLP-windows-staging-" + [Guid]::NewGuid().ToString("N") + ".json")
$receipt | Out-File -LiteralPath $receiptPath -Encoding utf8 -NoClobber
if ($code -ne 0) { throw 'Windows staging/self-tests failed; inspect the reported phase locally.' }
```

If a Store alias or shim shadows a prerequisite, pass its installed absolute executable path with `-Python`, `-Node`, or `-Git`. Do not change execution policy, run as administrator, or disable security features for this check. By default a new GUID-named folder under the user's temporary directory is removed at the end. `-KeepStage` retains it and prints its local-only path to standard error for an authorized isolated installation test. The wrapper does not open a native app, alter environment variables outside its process, contact a network service, touch the installed Orca profile, or overwrite an existing plugin. Retention is not an installation.

What is actually exercised:

1. Reject a dirty source checkout. Export **tracked committed bytes** using `git archive`; run against that copy rather than a mutable checkout. Before extraction, check the archive’s commit comment, bounded inventory, portable paths, and file types, and compare every archived file with its blob in the pinned Git tree. The archive command disables implicit Git line-ending conversion for that command only; no Git settings are changed. Archive attributes that omit or rewrite files still fail this check. After extraction, the validator checks that the extracted tree still contains exactly those Git blob bytes before running code from it. These are local exact-byte checks, not a signature.
2. Stage into a new plugin path plus separate empty fixture data. Parse `orca-plugin.json` and verify the expected plugin ID/API/worker/panel, narrowly allowlisted manifest capabilities, and every package file digest. Reject mismatched files, unexpected file names, Windows-reserved path names and reparse points.
3. Start the **packaged** bridge as a real Python subprocess. Request a nonexistent Run in the fresh fixture; require the exact `NOT_FOUND` receipt and creation of the SQLite store in fixture data.
4. From that exact exported source, run `python -m scripts.run_python_suite` and `python -m scripts.run_node_suite`. The Python runner discovers the unittest suite. The Node runner discovers every `tests-js/*.test.mjs`, requires a complete all-passed TAP footer, and uses the resolved Windows Python executable for the worker fixture. A Windows exit code of zero is portable/staging evidence, not evidence that Orca registered the native panel.
5. Print a path-free JSON receipt with commit, validation results, package and Orca manifest hashes, test counts and skips, process exit codes, cleanup status, and explicit untouched native gates. Do not publish raw stdout/stderr, local scratch paths, Windows user identifiers, auth output or account details.

If `failurePhase=pythonSuite`, inspect `pythonFailedTests` before changing
the Windows wrapper. It lists up to five known fixture IDs. A caught
error can include a fixed category such as `HTTP_DISCONNECTED`,
`CONNECTION_RESET`, `TIMEOUT` or `SQLITE_ERROR`. These labels describe
what was observed, not its cause; the receipt omits exception messages,
tracebacks and subtest parameters. Compare with the other path variant
on the same SHA. A passing retry shows the failure did not recur in
that attempt; it does not identify or fix the original cause.

On a slower test PC, pass `-NodeTimeoutSeconds 600` (default 180, maximum
900) to allow the complete fixture suite to finish. Orca's offline CLI has a
separate bound (`-OrcaTimeoutSeconds`, default 35, maximum 60). A timeout
fails staging and may report a stable reason code, never raw child output.
Increasing a budget does not skip tests or turn an incomplete suite into a pass.

Expected successful top-level outcome: `STAGING_TESTS_PASS` with classification `STAGING_ONLY`, `nativeGui=NOT_RUN`, `provider=NOT_RUN` and `cleanOrcaInstall=NOT_RUN`. Unknown states are never inferred from a manifest checksum or a passed fixture.

Windows CI uses a fresh canonical runner-owned temp directory to keep fixture paths unambiguous. It compares the default and spaces/Unicode scratch runs for the same Git SHA, package digests and test counts. The comparator requires both features in the normalized explicit root’s final directory name, not just an explicit argument. It saves only path characteristics, not the name or full path. The default Windows temp directory may also have these features. This comparison does not authenticate its inputs or certify a native install.

If the test machine already has the exact trusted Orca version, add `-Orca 'C:\path\to\Orca\resources\bin\orca.exe' -OrcaSha256 '<reference-cli-sha256>'` to the wrapper command. The path must be explicit and absolute; the wrapper never looks up Orca on PATH. It runs only the official offline `plugin validate` command against a fresh copy of the validated staged bytes. It does not run `plugin check`, install the plugin, or open the desktop. The receipt records `orcaOfflineValidate=PASS` and `package.canonicalStageSha256` on success. If the flag is absent the gate stays `NOT_RUN`; if it is requested and fails the wrapper exits nonzero. None of these outcomes changes an installed acceptance verdict.

For two receipts produced with offline Orca validation enabled, compare the
default and Unicode paths with `scripts.compare_windows_stages` and pass both
`--expected-orca-sha` (the independently verified CLI digest) and
`--expected-stage-sha` (the canonical package digest from a separate stage).
A mixed offline-validated and manifest-only pair is rejected. The comparison
checks the supplied receipts; it cannot authenticate their origin or certify
an installed app.

The wrapper requires `-OrcaSha256` with an independently verified
SHA-256 of the exact console CLI (not the Desktop executable or installer digest). A
missing pin or a mismatch prevents the CLI from being run and fails the wrapper. A match records
`package.orcaCliSha256`. This assumes the test installation is trusted and
not being changed concurrently; it does not authenticate neighboring binaries
or prove the desktop used that executable.

### Separate Windows Server x64 installer smoke

The [GitHub Server 2025 runner](https://github.com/actions/runner-images/blob/main/images/windows/Windows2025-Readme.md) is not a Windows 11 x64 workstation. The separate smoke requires Server build 26100 and a native x64 process in a disposable GitHub-hosted runner. It uses the pinned x64 installer and checks the installed binaries and live normal-folder plugin panel in a clean profile. A passing receipt reports `installedX64=WINDOWS_SERVER_ONLY`; workstation and product acceptance stay `NOT_RUN`. No user machine or provider account is involved.

The [two-Run Stop job](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48642609019/job/149495980031) on installed Server x64 separately verified that Cancel changed neither Run and Confirm stopped only the selected Run with no native launch. Its `CANCEL_NO_CHANGE_CONFIRM_NO_NATIVE_LAUNCH` receipt is not a provider acknowledgment or a Windows 11 x64 acceptance result.

The [Run journal job](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48655846684/job/149543302814) also checked that the first page showed the selected Run’s exact fixture labels after A → B → A and did not write to either Run. That does not cover later pages, live store replacement, or physical input on a Windows 11 x64 workstation.

### Establish a Windows Orca binary reference

1. Select the matching architecture in the [official Orca v1.4.290 release assets](https://github.com/stablyai/orca/releases/expanded_assets/v1.4.290). Compare `Get-FileHash -Algorithm SHA256 -LiteralPath $Setup` to the published digest before attempting extraction or installation:

   | Installer file | Published setup SHA-256 |
   |---|---|
   | `orca-windows-setup.exe` (x64) | `3b5ce75890158f4fcccddda3b2f9487f3bd2b621f4107fb98b52354273546b8d` |
   | `orca-windows-setup-arm64.exe` | `263727b65e69852362df45578bc44b3e0179b9170a4eee888acbf3c003a36d02` |

2. Use the reference CLI digest for `-OrcaSha256` or `--orca-sha256`. These values were derived by downloading both official setup files, matching their published outer digests, and extracting only the named payloads offline. The x64 installer contains `$PLUGINSDIR/app-64.7z`; ARM64 contains `$PLUGINSDIR/app-arm64.7z`. Both inner archives contain the following distinct PE files, with the corresponding architecture and console/GUI subsystem:

   | Architecture | Entry | Payload SHA-256 |
   |---|---|---|
   | x64 | `resources/bin/orca.exe` (CLI) | `87218ecde18345310965f073743a8098b60a62f424a083ce1b0745d46a504d0a` |
   | x64 | `Orca.exe` (Desktop) | `f932b0e74175447fb8d0e1d47e28296cfecd87f656acf1c11e3cb221e0a1361a` |
   | ARM64 | `resources/bin/orca.exe` (CLI) | `a86c55affb8e390f3a5434c0d9fa40b06e4df1087757cc63cdf77284f413a26e` |
   | ARM64 | `Orca.exe` (Desktop) | `116cb7b9b16d19a575f28921e4495c45e8a29d8899e0e291f9f63bf80922e57a` |

   Match the CLI at `resources\bin\orca.exe` under the chosen installation with `Get-FileHash`. Do not use the similarly named Desktop executable or an `orcad-template` copy. Never pass the outer setup digest or substitute the installed candidate's own hash as its expected value.
3. Record installer identity, architecture, and CLI digest separately. For desktop testing, separately record which Desktop executable and profile were observed. If the CLI matches but behavior suggests a mixed installation, compare only the relevant executable and companion resources against the same clean reference. A [historical Orca report](https://github.com/stablyai/orca/issues/39044) describes an older executable beside newer resources; it is not evidence of a mismatch on v1.4.290. Preserve the installed state on mismatch rather than replacing files piecemeal.

These hashes establish published payload reference bytes, not Authenticode verification, an installed CLI run, or native GUI acceptance. No Windows executable was run during the offline comparison.

## Installed Windows acceptance, a separate supervised phase

The [standard GitHub-hosted Windows runners](https://docs.github.com/en/actions/reference/runners/github-hosted-runners) used here are Windows Server on x64 or Windows 11 on ARM64. GitHub lists a separate [Base Windows 11 Desktop image](https://docs.github.com/en/actions/reference/runners/larger-runners) for larger runners. That option requires an eligible organization or enterprise and a metered setup, so it is not a standard runner label to add to this public repository. Use an explicitly authorized, isolated Windows 11 x64 desktop or VM. Do not transfer the repository, register a self-hosted runner on a personal PC, or enable paid capacity as part of a standard CI run.


- Retain the exact validated stage for the test; record candidate SHA, installed Orca version, provider runtime versions, and digest. Use a fresh isolated Orca user-data/profile, empty data, an isolated fixture project/worktree and explicitly authorized native provider accounts; never import a live user profile, credentials or logs. Resolve the tested Orca version's documented test profile mechanism before launching it. Keep production unchanged.
- In native Orca verify plugin discovery, worker registration, and create a Run from the actual panel. Trace the request through the worker and isolated backend to the corresponding exact native process, compare state after closing/reopening the test profile, then assert native Stop readback on that same target. A `protocol-ready` health response proves only that the bridge subprocess answered, without accessing the test database or starting a provider. A queued Stop is not a native acknowledgment.
- Stop confirmation is internal to the dispatch transaction. Do not call a bridge command with a fabricated peer list or binding to make a stopped status appear. Wait for the dispatcher to verify the native target and then read back the status through the panel or Supervisor view.
- A Run or Peer with provably no submitted launch can stop locally in the same transaction that fences dispatch. Receipts labeled `NO_NATIVE_LAUNCH` or `UNSENT_LAUNCH` are not provider acknowledgments and cannot satisfy acceptance for stopping an active native session.
- Run each required Windows row of the acceptance ledger on the pinned candidate, including account/native continuity, recovery and rollback, and genuine remote/desktop flows where applicable. Record the observed source profile, backend class, run/peer/launch/generation, native thread identity and ACK/outcome as sanitized evidence, or record the exact blocker. A missing account, host, native capability, or runtime remains NOT_RUN/BLOCKED.
- Roll back only the isolated test profile: stop only the process launched for that test; remove only the candidate plugin directory and test profile you created. Verify the frozen product branch and production profile were untouched. Do not remove unrelated valid data or force-kill all Orca instances.

Do not mark the complete harness DONE from this runbook or its staging receipt. Native GUI and product acceptance require distinct, observed Windows evidence.

### Preflight a copied SLP-Orca 1.3.0 project

On an authorized lab, with the old app stopped before taking the copy, run
from the exact Dreaming-SLP checkout:

```powershell
python -B -m scripts.inspect_legacy_copy --workspace 'D:\Handoff\CopiedProject' --isolated-copy
```

The workspace must already exist. A successful receipt reports compatible
schema and task counts and checks that referenced artifacts exist. It does
not read companion contents, expose legacy hashes, open the legacy app,
write a lock, migrate a project, or count toward installed acceptance.
A missing referenced artifact stops with `LEGACY_MISSING_ARTIFACT`; do not
repair or replace files in the original project based on this preflight.

### E04 Stop during quota failback

The local integration fixture reopens the database after Stop. An old quota
timer cannot reserve a newly available account for the stopped Run. An exact
reservation can be released if no move began. If a move was already pending,
late success stays fenced; releasing its lease receipt does not prove that
the provider never switched accounts. The uncertain account stays unavailable
to another Run while an unrelated account can still be reserved.

This checks durable state only. In the installed GUI, record separate results
for each cut point and compare the native dispatch log before and after Stop,
including after restart and quota reset. Do not claim native cleanup based on
lease expiry or a local release. If the adapter cannot prove that an uncertain
move is settled after Stop, leave that case blocked and keep the account hold.

### Remote qualification: distinguish revoked access from an offline route

The local metadata reader marks an offline or invalidated connection
`reattach_required` and withholds the latest cursor until the device explicitly
reattaches. A recovered route does not reactivate an old input or view lease.
A valid connection can compare its last-seen cursor to the host’s stored cursor,
but this is not a network liveness check, native turn receipt, or Stop acknowledgment.

Use only disposable accounts, devices or test clients and Runs provisioned for the test. Keep the normal same-Peer route handoff for M09-T01 separate. For the denial control, prove the two configured routes reach the same host and establish a separate client pairing scoped to a second disposable Run. Revoke only the first test pairing while the host is reachable. Both routes must deny the revoked pairing, and queued, unclaimed Stops from it must not dispatch or be inherited by the independently paired client. Confirm the second client can view only its own Run. Compare a denial with an actual temporary route interruption. If there is a client recovery UI, verify that revoked access requires new authorization rather than repeated connection retries or an “offline host” verdict. The synthetic test covers the authority decisions only, not a handset, network handoff, retry UI or live Stop.

For remote desktop input, the fixture also checks that an expired lease or
a backwards host clock requires a fresh owner grant, even after reopening
the store. Upgrading a legacy lease without a clock observation invalidates
input but leaves an independently authorized view intact. These checks
exercise permit state only. The actual host adapter must still observe
foreground focus and enforce the current lease at the point of input.

### Schedule pause: verify which Runs continue

For M12-T05, leave one Run already open from the disposable schedule, then pause after the worker claims a later occurrence. The schedule should show the already-open Run (or one waiting for Stop confirmation) and navigate to its exact Run panel. A second schedule and a manual wake on the same Bot should not appear in that schedule's list. Pause must not issue Stop; use the selected Run's normal Stop path separately. If the store changes during confirmation or readback, the panel must clear the Bot selection and require re-selection; it must not adopt the replacement or claim the action succeeded. The fixture verifies this readback through SQLite and the bridge, not through installed Orca.

### Rehearse a local database checkpoint on a disposable profile

Run from the staged plugin's `runtime` directory or the exact source checkout. Create three separate private directories first. The source must contain the disposable worker database, and the restore destination must be empty. Use explicit absolute paths:

```powershell
python -B -E -s -X utf8 -m dreaming_slp.checkpoint_admin --data 'D:\SLP fixture' --backups 'D:\SLP backups' capture fixture
python -B -E -s -X utf8 -m dreaming_slp.checkpoint_admin --data 'D:\SLP fixture' --backups 'D:\SLP backups' rehearse fixture --destination-data 'D:\SLP restore'
python -B -E -s -X utf8 -m dreaming_slp.checkpoint_admin --data 'D:\SLP fixture' --backups 'D:\SLP backups' restore fixture --destination-data 'D:\SLP restore'
```

The rehearsal checks the same destination volume, checksum, artifacts and revocation fences against one committed source snapshot without publishing a database. It does not take a source writer reservation; it may see the last committed state while a writer is active. A later restore re-evaluates current authority with a writer reservation held through publication; a passing rehearsal is not permission to publish. Verify the destination is still empty before running the separate restore command. The report contains a checksum on capture and fence counts on rehearsal or restore, with no local paths. The backup database itself is private and must not be uploaded to a public repository. No worker, provider, browser, remote device or scheduler is started. The restored file is a database only, not a copied worktree, browser profile, external artifact directory or vault. The CLI reports native resume and installed acceptance as `NOT_RUN`. Observing the isolated runtime and testing native rollback remain separate.

A separate package-level fixture replayed a real schema-1 source from `1ac21de2ee4b131894704b7fad54d43010f7e2c9` against staged `b7ba68741ed5ded7bb22085177452dfb76a3f800` on Windows and Linux. It verified the old source bytes, migrated a copy to schema 2, preserved one embedded artifact and its digest, and reopened an independent rollback copy with the old runtime. A damaged backup with the artifact removed and the outer checksum recomputed was rejected before publishing the destination. The original stayed byte-identical. This is packaged database evidence, not a GUI upgrade or rollback verdict.


### Separate the visible desktop from worker IPC

Observe the isolated Orca window independently, then use the actual test worker context (same user, elevation and profile) to read its local runtime status. Explicitly select the local runtime, never a paired server. From the candidate checkout, sanitize the private result:

```powershell
$rawStatus = & $Orca status --environment local --json
$statusCode = $LASTEXITCODE
($rawStatus -join "`n") | & $Python -m scripts.check_orca_status --exit-code $statusCode
```

[`runtime_access_denied`](https://github.com/stablyai/orca/pull/22341) means that caller was denied access, not that the visible app stopped. Older builds may return a less specific unreachable result. Neither result licenses restarting Orca, changing elevation, or weakening security. If the runtime is reachable, read back the exact disposable worktree separately with the same caller and explicit local selector before running the native GUI journey. The sanitized receipt does not contain paths, process or runtime IDs, and marks GUI, worktree readback, worker-to-profile correlation and worker launch separately as `NOT_RUN`.

### Correlate the loaded worker with its disposable store

After the exact candidate passes the postload inventory check, use a new
disposable Run with generation and sequence both 1 and a unique test
objective. Read `OwnerSnapshot` directly through the local bridge as the
authorized owner with `{"stopPreflight":true}`. Then call the exact local
development plugin through the pinned Orca binary:

```powershell
$Request = @{ run = $Run; storeInstance = $DirectBefore.result.storeInstance } | ConvertTo-Json -Compress
& $Orca plugin dev request local.slp-control dreaming.snapshot --panel slp-control --data $Request --environment local --json
```

Take a second independent bridge snapshot with no writes in between, and
bracket the worker read with fresh local Orca status observations. Reuse
the postload packet with those bracket observations in `before` and `after`.
Add the captured CLI envelope as `workerResponse`, both bridge envelopes as
`directBefore` and `directAfter`, and the actual CLI request as
`workerRequest`: `{pluginKey, name, panel, data}`, with `data` the parsed
request object. Pass this private packet to
`scripts.check_orca_candidate_inventory` with the existing fingerprint/PID
options, `--phase worker` and `--expected-run $Run`. The exact snapshot,
database instance, runtime/PID and request must agree. The checker redacts
the packet and does not authenticate where it came from. This is a
development-worker diagnostic, not proof that the installed production
plugin, GUI, provider, or launch authority works.
[Orca 1.4.290 plugin CLI reference](https://github.com/stablyai/orca/blob/v1.4.290/skill-guides/orca-plugin-authoring/references/cli.md#plugin-cli-commands)

### Check the Human form and Lead readback on one disposable Run

This checks part of `M02-T01`, not the Lead window jump. Start with an empty disposable Run, no Peers or provider session, and retain a private raw snapshot. On an isolated Orca desktop hosting the exact candidate, use the loaded plugin key (not a directory and not `--scenario`). Minimize or hide the window before using actions. [Orca 1.4.290 panel action reference](https://github.com/stablyai/orca/blob/v1.4.290/skill-guides/orca-plugin-authoring/references/workflow.md#L36-L71)

In one live shot: start without the disposable Run selected, then press its exact Run ID, type into `Mục tiêu Task`, `Phạm vi`, `Đầu ra`, `Tiêu chí` and `Đường dẫn tài liệu 1 (tùy chọn)`, then press `Gửi cho Lead`. Do not select a production Run: panel state may roll back after the shot, but the Task request persists. Keep the screenshot and raw receipt private. Do not retry an uncertain submission until readback establishes whether it committed.

After the shot, read the exact Run snapshot again and the exact request through the authorized Lead inbox, before approval or any other mutation. A local JSON packet can be piped into `python scripts/check_panel_task_proof.py`: include `candidate` (full SHA), `run` (Run UUID), `shot` (Orca result body), `submittedActions` (the exact private array passed to `--act`), `before`/`after` (snapshot result bodies), `lead` (the `LeadRequests` detail result), and `expected` with `goal`, `scope`, `output`, `criteria`, and `paths` taken independently from the intended form inputs. The Human snapshots must include the database instance (request `{"taskSubmission": true}`), and the assigned Lead reads the detail with `{"requestId": "<request UUID>", "storeInstance": "<instance from the Human snapshot>"}`. The checker requires one instance across all three readbacks and rejects changes outside the single new request. The literal attachment string is compared without reading its file. It emits no raw request fields, cannot authenticate the sources, and does not promote the ledger. Verify actual Lead B selection and window jump separately; this check alone cannot pass `M02-T01`.

In a separate disposable Run, use `Thêm đường dẫn` to enter multiple
references with spaces and Vietnamese text, then remove one middle row.
Compare the complete ordered literal list in Lead's inbox. To use the evidence checker for multiple untouched rows, log one add action
per row after the first and one fill per retained row; leave the first path
untouched if supplying no attachments. Run any edit/remove journey separately:
the checker accepts the direct compose-and-submit sequence only, validates
the recorded action input and Orca 1.4.290’s maximum of 20 actions per shot,
and cannot authenticate which controls actually ran. If the sequence exceeds
20 actions, use an independently observed manual desktop journey instead.
Also add distinct **Tiêu chí** rows, remove a middle row, and verify the Lead
inbox and the approved Task preserve the remaining order. Check that an empty
or duplicate criterion cannot be submitted, and that a pending draft keeps
its exact list after restarting the worker.

The optional CI job installs `requirements/windows-ci.txt` (pinned IANA timezone data) and runs staging only on Windows. A successful CI receipt does not certify the real Orca Desktop or vendor-provider acceptance.

Use a short, empty, user-writable path for the first Windows staging run, especially when testing a host that already failed to unpack deep vendor paths. Supply that existing directory by absolute path with `-ScratchRoot`; the script creates and removes only its own unique child. Record an overlong checkout as a setup issue, not a product pass. Repeat from a separate path containing spaces and non-ASCII characters once the short-path baseline succeeds; neither case requires changing global Git or Windows settings.

Pass `-ScratchRoot` the absolute path to an existing directory on a local drive for explicit short-path and Unicode-path checks. The validator creates and removes only its own fresh child; it rejects scratch directories inside the checkout or reached through reparse points. The receipt reports `scratchRootMode=EXPLICIT` instead of the root path.

### Optional local Paseo setting diagnostic

This is **not** an installed acceptance test. Use the pinned Paseo CLI 0.19.1, its matching SDK (`npm --prefix orca ci --ignore-scripts`), and a newly created disposable daemon and fixture checkout. Give the daemon separate empty provider and application homes, disable relay, and bind only to explicit loopback. Create one temporary local workspace through the official CLI. Do not reuse a signed-in profile.

Pipe a private UTF-8 JSON packet into `node scripts/probe_paseo_read_only.mjs`. It must have exactly these fields: `purpose: "disposable-read-only"`, `endpoint` (the local `ws://127.0.0.1:PORT/ws`), `cwd` (absolute fixture checkout), `serverId`, `workspaceId`, `providerModel` (an exact listed `codex/MODEL`), and `operationId` (a unique retry key for this logical probe). Take the IDs from that isolated daemon and workspace, not from production. Do not put tokens or account credentials in the packet.

The probe checks the daemon, workspace, and model before creating a no-prompt record with the read-only option. It emits no raw identifiers. An uncertain record outcome or deadline may still leave the record in the disposable daemon. Do not retry with a new key; inspect or stop that isolated daemon and keep production untouched. A successful result proves only the daemon's readback of the setting, not native sandbox enforcement, authentication, a provider turn, or installed acceptance.

### Two simultaneous Runs: file changes and isolation

For the File Changes portion of M05-T01, prepare a disposable Git repository and two separate registered worktrees from one pinned base. Configure the isolated Orca host's Runbox repo and root, never the production directory. In the actual panel create and select two separate Runs with authorized assigned Tasks, one to each worktree. Keep both active, edit the same tracked filename differently in each, and add distinct non-ASCII test filenames. Commit one Task's edit locally and leave the other's staged or unstaged. Do not push these fixture commits.

On each Task, press `Xem file thay đổi`. Compare only that Task's list against independently captured Git base-to-HEAD and working-tree status for its registered worktree. As a control, edit the committed file back to its allocated base bytes without committing again. The path should appear in both lists even though its current bytes match the base. Advance the default branch in the disposable repository independently; it must not change either Run's allocated base. Select the other Run and verify no first-Run filenames or prior list remain. An unauthorized neighboring Run must not expose filenames even if it has the same Task ID. Keep synthetic filenames in screenshots and report only sanitized receipts. To close M05-T01 also verify genuinely overlapping host execution, each Run's cwd, temp/data directory, live port and exit, and that the base checkout's dirty state stayed unchanged. The portable test obtains distinct loopback ports from the OS; it does not verify a host port allocator or certify this installed flow.

Before native collection, the fixture command
`node --test --test-name-pattern="opt-in Orca worker reads only" tests-js/orca.test.mjs`
rehearses A → B → A with the worker, using two different edits to the same
tracked path and distinct Vietnamese filenames. It commits A, checks that B
stays dirty, and includes a third Run whose worktree is denied. Record this as
worker evidence only. For the installed result, repeat the same sequence in
the rendered panel and keep the candidate hash, Orca version, selected Run/Task,
and independent Git status for each step. An upstream [source-build renderer journey](https://github.com/stablyai/orca/blob/v1.4.290/tests/e2e/golden-journeys/golden-source-control-open-diff.spec.ts)
is a separate rehearsal, not the installed candidate.

For M05-T04, include a tracked script whose executable bit is recorded in the
base Git tree. A Windows capture must carry that bit from the Git index rather
than from filesystem metadata. For a Linux snapshot containing a new executable
or an unstaged executable-bit change, Windows restore must report
`EXECUTABLE_DELTA_UNSUPPORTED` without creating a target worktree. Verify the
same snapshot on Linux and record the restored file mode. The portable
regression exercises real Git metadata but does not run the Windows product.

Also use repo-local `text eol=crlf` and `text eol=lf` attributes for two
synthetic Vietnamese-named files. A CRLF file can have an LF index blob and
still show clean in Git. After editing it in two separate worktrees, capture
and restore only one of them. Compare both Git status and independent SHA-256
hashes of disk bytes. The selected edit must be restored without changing the
base checkout or the neighboring worktree, and the LF control must stay LF.



### Credential-free native thread identity diagnostic

With independently pinned Codex executable bytes and reported version, run
`python -m dreaming_slp.native_probe "<absolute executable>" --expected-version "<version>" --expected-sha "<SHA-256>" --thread-readback`.
This starts two fresh ephemeral threads in a disposable, empty profile with a
read-only sandbox. It requests only each thread's metadata (`includeTurns=false`),
confirms distinct identities, and checks that each reply matches its own thread
and test workspace. The receipt does not contain thread IDs, paths, or content.
An unavailable sandbox, a rejected metadata request, or a mismatching reply
cannot produce `ephemeral_readback=verified`. The probe never signs in, refreshes
an account, runs a provider turn or attempts resume. This diagnostic cannot
satisfy M03-T02, native turn, or cross-account continuity acceptance.

### Discovering a saved Codex thread does not authorize binding it

Codex 0.173.0 can return older threads without recorded creator IDs even when
account-scoped discovery is requested. Use discovery only to find candidates,
not to authorize an SLP Run or attach to a native thread.
[Codex App Server: local history by account](https://github.com/openai/codex/blob/rust-v0.173.0/codex-rs/app-server/README.md#local-history-by-account)

The local migration negative control
`test_legacy_discovery_cannot_attest_migration_even_at_matching_workspace_and_thread`
checks that matching workspace and thread metadata cannot close a migration.
The exact binding, the independently authorized attestor, native readback, and
the challenge verdict must all agree. A later live test must separately observe
the account and model provider, the same persisted native thread, and two
distinct completed turns including the successful in-memory recall. The fixture
does not inspect a live account or its history.

### Native private-marker continuity is separate from the SLP Goal

For M03-T02 use a fresh synthetic marker and an authorized disposable native thread. Verify the exact worktree and native thread, recover the intended terminal if it is still connected but orphaned, then read its fresh stream cursor before consuming a one-use input claim. If readiness cannot be established, do not consume that claim. Verify first-turn delivery exactly once from the selected stream, request recall in a second turn on that same native thread without supplying the marker again, and compare the response in memory. Do not write the marker to test files, local checkpoints, acceptance artifacts, or screenshots; record only the permitted digest and scoped evidence. A prior result on another version is not a result for this build.

Dreaming-SLP's Goal and acceptance gates are independent of provider Goals. In the pinned [Codex 0.172.0-alpha.2 handler](https://github.com/openai/codex/blob/rust-v0.172.0-alpha.2/codex-rs/app-server/src/request_processors/thread_goal_processor.rs#L323-L350), an ephemeral thread has no rollout path for native Goal readback. Do not set a provider Goal to probe status; setting an active native Goal can start a turn. Provider Goal state does not authorize SLP completion, nor does an unavailable native Goal prove loss of thread continuity.

Before a live provider turn, check the binding in this same test profile: loaded candidate digest, Orca version, actual executable/version selected by the Orca worker and availability of the authorized test account. A shell version or an unauthenticated diagnostic handshake alone is not executable attestation. Record version mismatch separately from a missing test account. Never import production tokens to fill an empty test profile.

### Qualify the optional local browser component without Orca

From a clean checkout with Playwright in a disposable Python environment, run
`python -m scripts.probe_browser_profiles --browser-executable <absolute-trusted-executable> --expected-browser-sha <verified-sha256>`.
The probe creates two fresh persistent directories and checks that each keeps its own
cookie and localStorage across new tabs and driver restart. It also attempts a
cross-profile read using the wrong fixture actor. A simulated owner takeover checks
that stale clicks do not change the local fixture, and only a fresh input lease can
resume work. Same-origin redirects must work; a second loopback origin independently
counts requests and must receive none from the browser. It never uses personal browser
profiles or real logins. The receipt is component-only, even if all checks pass;
it cannot certify the installed Orca panel or native M08 acceptance. Do not disable
Chromium sandboxing to obtain a result.

### Qualify Orca's visible browser without real logins

Orca 1.4.290 documents [visible per-worktree Chromium tabs](https://github.com/stablyai/orca/blob/v1.4.290/docs/site/content/docs/browser/overview.mdx#worktree-scoping) and [separate session profiles and CLI control](https://github.com/stablyai/orca/blob/v1.4.290/docs/site/content/docs/cli/overview.mdx#browser-profiles). Worktree scoping does not by itself isolate cookies. This test qualifies an upstream surface, not the Dreaming-SLP browser policy, takeover, downloads, or remote routing. Retain the policy-controlled Playwright transport; do not enable automated input through Orca on the basis of these results.

1. In the exact isolated desktop candidate, prepare two disposable local worktrees and two newly created non-default Orca browser profiles. Do not clone a personal profile or use a remote workspace. Run `python scripts/browser_profile_fixture.py` on the tested host and keep it running throughout the restart. It prints a fresh loopback fixture URL and serves only the synthetic test page and its script. It does not log request paths, cookies or headers.
2. Open the same printed URL in a visible tab for each explicit worktree and profile. Confirm both lines read `unset` before any click. Click **Set fixture A** in the visible A tab, and **Set fixture B** in the B tab. Both cookie and storage must match each tab's marker.
3. Check the CLI against the visible tabs. In the commands below, `$Orca` is the trusted CLI executable path, `$Worktree` is the independently obtained exact worktree selector, and `$Page` is the matching stable browser page ID from the restricted listing. Do not target the active/default page. Compare the observed profile and fixture URL with the authorized values before taking a snapshot. Run the check for both worktrees.

   ```powershell
   & $Orca tab list --environment local --worktree $Worktree --json
   & $Orca tab profile show --environment local --worktree $Worktree --page $Page --json
   & $Orca snapshot --environment local --worktree $Worktree --page $Page --full --json
   ```

4. Open another tab with the same explicit profile in each worktree and repeat readback. Restart the isolated Orca test instance without stopping the fixture server, resolve the current page IDs again and repeat. An old ID must not be reused without fresh validation. Try the exact ID of a closed fixture tab and check that the read fails instead of reading another tab. For a missing or mismatched profile, abort before snapshotting; do not recover by falling back to the default profile. Record native failures as observed.
5. Keep raw IDs and UI frames private. Record only the candidate, host/Orca version, whether each independent profile matched in both UI and CLI, and whether the negative controls rejected. Even a passing upstream result leaves M08-T01 open until the installed SLP Run/Task binding to the exact profile and tab is observed. M08-T02 through T05 require separate checks.

For M03/M04 keep the Orca default, selected ChatGPT workspace and the exact
Peer thread separate. In the [pinned Codex App Server](https://github.com/openai/codex/blob/rust-v0.172.0-alpha.2/codex-rs/app-server/README.md#workspace-switching-experimental),
switching to another workspace stops the loaded threads. Do not use workspace
switching as a live-handoff mechanism. A generic `account/updated` is not proof
of a migration; treat an exact thread closure as loss of live readiness even
if the ID remains in a cached binding. Check exact thread and turn state by a
separate readback. If the owner changes the Orca default independently, preserve
their choice rather than restoring a prior observation. The portable Paseo
fixture checks readiness fencing only, not the native workspace switch.

### Codex skill discovery preflight

With the trusted, pinned Codex CLI, run
`python -m scripts.probe_codex_skill_catalog "<absolute executable>" --expected-version "<version>" --expected-sha "<SHA-256>"`
from the candidate source root (the Linux command takes the absolute Linux
executable path). Use independently verified executable bytes and version. The
probe requires an empty profile and does not sign in or refresh. It stages two reviewed
versions of a synthetic document skill in separate disposable repository roots
and checks exact path, enabled repo scope, and package digest against the
readback from the pinned App Server. The same name in the neighboring root is
a negative control. No shared profile is changed.

A successful receipt says `NATIVE_DISCOVERY_ONLY`. It is not an installed
Orca check, does not start a thread or execute a skill, and cannot pass M11-T05,
which requires two real native invocations. Recheck the exact Run pin and
current grants before that separate test.

### Peer Stop: provider turn versus retained Orca session

Do not count an interrupt request acknowledgment or an idle provider as proof
that an owned Orca terminal was stopped. In the pinned [Codex interruption
tests](https://github.com/openai/codex/blob/rust-v0.172.0-alpha.2/codex-rs/app-server/tests/suite/v2/turn_interrupt.rs),
an interrupted turn has a completion notification for that exact thread and
turn. A naturally completed turn is still completed, and pressing Interrupt
again may be rejected because there is no active turn.

Use the exact installed candidate and two concurrent Runs with separate owned
terminals, reusing the same Peer profile and synthetic Task label in both.
Capture the actionable Run generation, Task, attempt, native thread/turn,
worktree, and Orca terminal identity before each action. Keep raw values
private. Re-resolve these independently on the owning host after the action.

- **Active turn:** Click Stop Peer in Run A while it streams. Verify only the
  targeted native turn was interrupted and the exact owned target is quiescent
  by host readback. Do not infer either result merely from a button response.
  Independently verify Run B still streams and Run A still accepts unrelated
  work.
- **Assignment changed:** Keep the original control identity, then replace
  that Task's attempt through the normal workflow and refresh the same Run.
  Verify the old control cannot send Stop for the replacement, while the new
  control carries the new attempt. Unrelated activity alone must not disable a
  still-current control. Keep a second native readback for the neighboring Peer.
- **Natural finish before the action:** Wait for the same turn to complete
  naturally just before acting on its earlier visible control. Preserve the
  native Completed result. No active turn, timeout, and a mismatched or
  ambiguous readback are not proof of interruption. Do not retry by handle
  search, profile name, or a broad cancel operation.
- **Finished Peer with a retained session:** Treat releasing the exact owned
  Orca terminal, if that operation is implemented and authorized for the
  pinned host, as a separate lifecycle result from turn interruption or Task
  closure. Verify that only the retained terminal is released, the previously
  completed turn and Task evidence remain intact, and neither Run nor its
  neighboring session is stopped. If the exact release operation is
  unavailable, record this case as blocked; do not replace it with Run Stop.

These checks supplement, not replace, the 20-Peer streaming run for M02-T03.
Measure click-to-acknowledgment and event gaps separately. M01-T04 and M03-T04
still require the cross-Run authorization and stale-generation negative
controls on the installed candidate. Nothing in this procedure changes an
acceptance verdict without evidence from the installed host.

### Restore destination freshness (M13-T05)

Use a new owner-controlled directory on the local test volume, with no other
SQLite writer or backup application using that destination. Before the valid
restore, place each synthetic orphaned sidecar (`-wal`, `-shm`, `-journal`)
next to a separate absent destination database, including a path with spaces
and Vietnamese text. Each restore must return
`RESTORE_DESTINATION_NOT_FRESH` without publishing a database, deleting the
sidecar, or changing the original. Then restore to a distinct unused path and
check artifact and recovery receipts. A filesystem without atomic no-replace
hard links must report `ATOMIC_INSTALL_UNAVAILABLE`, not fall back to
overwriting or publishing a partially staged database. The preflight checks
hard-link identity and no-replace behavior with tiny files in the temporary
staging directory under the actual destination parent before copying any
backup bytes. Use the intended restore volume, not a different scratch volume.
Microsoft's [filesystem comparison](https://learn.microsoft.com/en-us/windows/win32/fileio/filesystem-functionality-comparison#functionality)
lists hard links for NTFS but not exFAT or FAT32. Verify on the selected host;
a passing preflight is not an installed restore or concurrency verdict.

If the backup includes
an active native binding, verify that the restore receipt reports it in
`nativeTargetsNeedingReview`. The copied binding is historical only:
observation, revision, and Stop must not act on the original native session
from the restored database. Keep the live original unchanged and inspect its
native receipts separately. Do not attempt blind rebinding to resume.

If the backup includes an in-flight provider account move, verify the copied
move is fenced. Its late ACK cannot become a new continuity receipt and the
copy must not call the provider to retry or reconcile a migration. An old
account lease must not authorize an operation or release its reservation in
the copy. Record `providerMovesNeedingReview` and `providerLeasesFenced`
from the restore receipt. The copied expiry is not a live account lock
shared with the original instance; use isolated accounts for post-restore
testing, and do not resume copied Runs against existing live sessions.

### Orca activity observations (M02-T02)

The [Orca 1.4.290 host contract](https://github.com/stablyai/orca/blob/v1.4.290/docs/reference/plugin-host-api.md#agentslist)
supports an explicit workspace on `agents.list` starting with API 1.10 and
requires `agent:read`. The read-only adapter has fixture coverage but is not
connected to the panel: current provider receipts do not establish the exact
Orca terminal, workspace and session together. This build has not requested
the additional capability. Do not use the focused workspace as a fallback.

Once the host supplies the exact owner-bound launch receipt, qualify two
same-profile agents in separate local workspaces, changing the focused Orca
workspace between observations. A late or incomplete state notification must
not retarget the selected Run or reset a heartbeat clock. After dropping a
notification, compare a new explicit read with the exact native identity.
Confirm the original state-start time is unchanged by repeated reads,
replacing or disconnecting the exact instance invalidates old observations,
and reduced motion preserves the status text. In a disposable terminal, include
same-handle session replacement: Orca's [CLI session guide](https://github.com/stablyai/orca/blob/v1.4.290/skill-guides/orca-cli.md#agents-by-id)
distinguishes terminal identity, Orca session identity, and the provider's
conversation identity. A successful launch response is not evidence that
the agent has reported a session yet. The current SLP dispatcher binds the
provider's own target, not the receipt of an Orca launch. Do not infer those
identities are equivalent. A missing pane from [truncated terminal inventory](https://github.com/stablyai/orca/blob/v1.4.290/docs/reference/plugin-host-api.md#terminallist)
is not proof of a terminal release, nor does Orca's focused-workspace close
permission establish SLP ownership. An Orca state or transition is
not a native provider heartbeat, completion receipt, or Stop acknowledgment.

### Scheduler lease under clock changes (M12-T01/T02)

For non-UTC schedules on Windows, first check IANA timezone support with the
same Python executable configured in the plugin. If zone data is missing, use
a disposable virtual environment and install the hash-pinned timezone data
from the candidate checkout with `python -m pip install --require-hashes -r
requirements/windows-ci.txt`. Use that environment's Python for staging and
for the test; do not change the system clock or install into production Python.
The staged CLI should preview `Asia/Ho_Chi_Minh` with `+07:00` and skip the
nonexistent 02:30 local time on the New York spring-forward date. An unavailable
zone must return `TIMEZONE_UNAVAILABLE`, never silently switch to UTC.
The preview is read-only and does not prove a scheduled wake.
The packaged timeline fixture (`M12-T03`, `PACKAGE_STAGING`) also saves the
schedule, runs it against injected UTC timestamps, and compares the resulting
occurrences and Runs with the preview. It checks the first occurrence in the
repeated hour in autumn, the missing hour in spring, and replay without duplicate
Runs. It does not change the host clock or exercise a running Orca desktop.
For commands that use the isolated schedule database, the host CLI checks the
database and SQLite sidecars before opening them. A foreground watcher repeats
that check before each sweep and stops with `SCHEDULE_STORE_UNAVAILABLE` instead
of proceeding on an observed invalid path. This is not an OS sandbox or
protection against concurrent filesystem replacement.

Use the isolated candidate store and an injected clock for this negative
control; do not adjust the machine clock. Collect a due tick, claim it at a
later time, restart the scheduler, and inject a time before claim issuance.
The original claim must neither wake nor retry, and another worker must
not take the still-reserved slot. At the issuance boundary the live claim
may commit exactly one wake. A journaled result can be read again without a
new Run. For an upgraded legacy claim with no issuance time, verify that it
cannot dispatch and that reclaim at expiry preserves the same wake ID.
Record this separately from a real Windows sleep/wake sequence.

### Task submission after reopening Orca

In a disposable Run, interrupt the request before it reaches the Kernel,
then reopen the installed panel for that Run. If the private worker journal
already saved the draft, it must offer the exact same request and path list.
After a durable commit whose acknowledgment was not seen, reopening must
show the existing request in the same Run, without submitting again. Use a
second Run as a scope control. A Node restart fixture covers the worker
contract; keep actual installed storage and renderer restart as separate
evidence. Restore a copy of the exact Run in a separate data directory and
verify the same pending journal cannot open or submit into the copy. The
supported restore command gives the copy a different store identity; do not
use a manual database file copy as a replacement for that command. Keep
private paths and the submission journal out of public logs.

### One-click Lead pane focus (M02-T01)

The [Orca terminal focus contract](https://github.com/stablyai/orca/blob/v1.4.290/docs/reference/plugin-host-api.md#terminalfocus)
accepts a terminal ID and can report that it did not focus it. The
preparatory adapter is fixture-only and is not wired or granted the extra
capability. A product button needs the current owner-bound Lead launch
receipt, with exact local workspace, terminal and Orca session. Do not select
by title, profile, or whichever workspace is already in front. The adapter
requires a complete workspace inventory that resolves the exact workspace as
a local worktree. It refuses duplicate session bindings and checks the same
terminal and session again after a focus acknowledgment. The packaged local
stdio journal accepts host-constructed requests only: writes require both an
exact Run grant and a local host grant; reading the recorded Jump target also
requires the Run owner. These grants are not issued by the panel. The CLI
arguments identify the caller chosen by a trusted host, not an authentication
mechanism for another user or a network service. A host-only controller links
the journal, launch and focus adapters, but requires an injected trusted local
runtime scope and checks the selected Run owner before acting. In that
explicit test host only, use **Kiểm tra khởi chạy Lead**, then **Khởi chạy Lead**.
The normal installed manifest has no native launch grant or runtime identity
handshake. An ACK without current authority or an unchanged, verified session
does not register a pane; do not retry it as a new launch.

For pinned Orca 1.4.290, use the actual plugin worker's
[`agent.launch` host method](https://github.com/stablyai/orca/blob/v1.4.290/docs/reference/plugin-host-api.md#agentlaunch)
for a native Lead launch check. It starts an agent CLI and returns a terminal
ID. Do not substitute the public [`orca agent launch` command](https://github.com/stablyai/orca/blob/v1.4.290/skill-guides/orca-cli.md#starting-agents)
even if it returns a terminal: the public route follows the Chat/CLI setting
and may instead return a chat. If you exercise the CLI independently, record
its route and outcome kind separately.

The [pinned status command](https://github.com/stablyai/orca/blob/v1.4.290/src/cli/runtime/status/status.ts)
observes the selected profile's local IPC, not the worker's identity.
`workspace.list.hostId=local` labels a workspace and does not establish
which desktop profile owns the worker. Correlate the exact installed worker
with its intended live runtime and disposable profile independently before
enabling or attempting launch/focus. If that evidence is missing, leave the
path unavailable. Read the terminal returned by the actual worker and then
independently verify its later session in the exact approved worktree. In a
second disposable profile or after replacing a runtime, confirm stale or
foreign controls issue no launch or focus call. Keep raw identifiers and
status metadata private; do not open or distribute authentication metadata.

In the installed candidate with two disposable active Leads, start from
Lead A's window, select Run B, and click **Mở cửa sổ Lead** once. The
button checks the current target and consumes its offer within this click;
a missing or stale offer must not send a focus request. Observe the actual focused
pane and keyboard focus independently. Reopen with B's old session replaced
and confirm a stale control cannot focus the replacement. A successful
vendor ACK plus matching active workspace is still not a readback of the
exact pane. If another focus request wins, leave the selection alone and do
not retry automatically.

For the Task journal check, separately exercise worker restart and full app
restart. If two views of the same Run are supported, use the same recovered
request from both and count one Lead inbox entry. Do not infer conditional
writes across independently running Orca instances from the shared
plugin-storage interface. Keep the restored data-copy test separate.

### Foreground local scheduler (M12)

The staged package includes `runtime/scripts/run_local_schedule.py`. On the
installed test host, point the approved Python executable at this helper and
the isolated data directory. It does not install a service, ask for network
access, or start a model. An example from the staged directory:

```powershell
python -B -E -s -X utf8 .\runtime\scripts\run_local_schedule.py --data 'D:\Isolated SLP data' watch --target 'fixture.daily' 'fixture' --interval 5 --cycles 2
```

Create the synthetic Bot and saved Schedule first. Use the actual approved
data directory rather than the example path. Each line reports one sweep,
target ordinal, receipt status and count of Run IDs, not their values. Omit
`--cycles` only for a foreground run you intend to stop with Ctrl+C. The
worker uses actual wall time per sweep and rejects `--at`; one-shot
`tick` is for injected times. Verify the stored occurrence and the Bot's
Run ledger after restarting the worker. For the installed Windows sleep
case, use real Windows sleep/resume and collect separate timestamps.

### Local event subscription (M12)

The local runtime can bind one trusted producer and event type to an owned
Bot. Subscription setup requires explicit source and Bot permissions. Only the
named producer can queue an opaque event ID, and the drain requires the exact
target and current generation. The ledger persists acceptance before dispatch,
replays return the existing receipt, and restoring a checkpoint pauses the
copied subscription. The restore receipt shows `localSubscriptionsPaused`.
These are host API operations; the panel does not yet bind external sources,
and no event listener, OS service, or provider is started by this path.

For a Kernel completion source, bind the subscription while the exact owned
Run is open. The trusted producer must have read access to that Run as well as
ingress access to the subscription. It checks the recorded `CompleteRun`
event and the original Run generation before queueing an occurrence. A
caller-supplied event ID cannot impersonate that completion. The integration
fixture verifies an independently reviewed Run and retries the same observation
without creating another downstream Run. No source polling service is installed.

From a staged package, an operator can arm and check one pair explicitly:

```powershell
python -B -E -s -X utf8 .\runtime\scripts\run_local_schedule.py --data 'D:\Isolated SLP data' --trigger 'fixture.completed' --bot 'fixture' arm-completion --source-run 'fixture-run'
python -B -E -s -X utf8 .\runtime\scripts\run_local_schedule.py --data 'D:\Isolated SLP data' --trigger 'fixture.completed' --bot 'fixture' observe-completion --source-run 'fixture-run' --generation 1
```

Use the same test data directory and the generation returned by arming. Both
the Run and the Bot must be owned by the local human profile. Checking before
completion does not queue work; a repeated successful check reports zero new
Runs. This command does not configure a background service or start a provider.
Add `--wait 30` to retry the same pair in the foreground for up to 30 seconds.
It retries only while the Run is open or the accepted wake is pending, and
exits on a scope or generation change. If still waiting at the deadline, it
reports `COMPLETION_WAIT_TIMEOUT` without starting another check. An in-progress
SQLite transaction may finish after the deadline. The timeout does not cancel
an occurrence already accepted into the ledger. Ctrl+C stops the foreground observer.

### Peer filter persistence

In the installed panel, choose a Run with an active and a non-stoppable Peer. Use the keyboard to cycle the Peer filter buttons and confirm the written filter label and rendered Peer list agree. Reopen the panel and verify the choice remains; select a second Run and confirm none of the first Run's Peer rows or Stop controls remain. Restore **Tất cả Peer** and verify the task/Run states did not change. The portable worker tests cover preference readback and selection scoping, not native keyboard focus, rendering, or live Stop.

When validating the Run view under a local bridge interruption, retain only the last summary for the exact selected Run: original read time, sequence and counts. No stale Peer Stop or Task submission may be available. If the Run leaves the authorized list, the worker denies access, or the store identity changes or cannot be verified, remove even that summary. Restore the bridge and verify readback at or above the last observed sequence. This does not replace the separate live heartbeat-loss test.

As a File Changes negative control on a disposable worktree only, hide a changed tracked file using Git's `assume-unchanged` flag. The panel should report that it cannot verify the list, not report zero changes or read the neighboring Run. Remove the fixture flag and verify the file reappears as pending. This adds a check to M05-T01 without replacing the independent Git comparison.

For M07-T02, enqueue one harmless local fixture tool call and hold it before claim. In the Task view read the selected Peer’s stored MCP permissions, choose **Thu hồi quyền server/tool** for the exact entry, and confirm the affected Peer and Run. Verify the stored revision increases once, the same-named tool on another server is unchanged, and the queued call never reaches the fixture. A previously dispatched call needs independent cancellation or reconciliation; do not count revocation as cancellation. The portable stdio fixture proves denial before claim, not native Orca input or outbound transport.

An unresolved Task submission can be unlocked for editing by abandoning its exact pending request. Exercise cancellation both before and after the worker reserves the request. Verify the abandoned request cannot arrive later from a stale worker and the edited submission receives a new ID. A different reserved request must not be removed. If the Lead already received the request, cancellation is rejected and the UI reads the submitted state instead. This is not a withdrawal of an already submitted Task.

### Separate Orca API availability from execution

From the installed candidate's panel, press **Kiểm tra khả năng của Orca**.
The report only checks whether that worker surface advertises the five named
APIs. Confirm it does not launch an agent, move keyboard focus, or display
native IDs. Even if every method is exposed, verify its actual authorization,
the same-profile local runtime identity, and the exact Lead pane in separate
steps. This output cannot pass M02-T01.

Before the native GUI journey, run `python -m scripts.native_preflight` from
the actual test worker's user session. Require
`windows11X64Host: native_x64_workstation` for the Windows 11 x64 matrix.
For GUI work, also require `windows11X64GuiPreflight: candidate`: the visible
station, the calling thread's input desktop and a disposable named-pipe
round-trip must all be observed. The [Win32 input desktop flag](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-getuserobjectinformationw)
is read-only. If it is unconfirmed, do not send UI input or switch desktops.
This is a preflight at one moment, not evidence that Orca rendered anything or
that the session will remain available.
The host probe distinguishes Windows Server from workstation builds, Windows
10 from Windows 11, and native x64 Python from emulation. If it returns
`unknown`, the host requirement is unverified. A matching host label alone
proves neither ownership nor authorization to run an installer. The read-only
[Windows station visibility check](https://learn.microsoft.com/en-us/windows/win32/api/winuser/ns-winuser-userobjectflags)
reports `display: missing` when that process has no visible window station,
and `unknown` if the station cannot be queried. A `possible` result is only
a prerequisite: it does not prove an unlocked desktop, a visible Orca window,
or access to Orca's runtime. Record the GUI and IPC gates separately.

### Scoped smoke in a separate Windows 11 x64 lab

On a separately authorized disposable lab with the pinned Orca version already
installed, run this from a clean checkout of the exact candidate:

```powershell
python -B -m scripts.workstation_smoke --authorized-lab --install '<canonical Orca installation root>' --scratch '<existing disposable lab scratch root>' --candidate '<full Git SHA>'
```

This does not run an Orca installer or launch a provider. It requires the actual
host to be a Windows 11 x64 workstation running native x64 Python in a visible
window station. Both existing binaries must match the pinned references above.
It opens an isolated Orca profile, checks normal local-folder plugin installation,
and observes one fixture panel. It cleans up only its own scratch and process.
Do not use a live profile, a production machine, or a lab that has not been
authorized. The flag is a lab operator assertion, not an authorization mechanism.
A passing `WINDOWS_11_X64_SCOPED_FOLDER_PLUGIN_OBSERVED` receipt is a smoke test;
`orcaInstaller`, `provider`, and `windowsAcceptance` stay `NOT_RUN`. It does not
close a mandatory acceptance row or attest the host's provenance.

With the same prerequisites, append `--case two-run-task` to check one
scoped handoff instead of the panel-only smoke. The test creates two synthetic
Runs, reopens the exact owned desktop profile, checks one Task reached the
selected Lead inbox, and verifies the neighboring Run was unchanged. The
`WINDOWS_11_X64_SCOPED_TWO_RUN_TASK_OBSERVED` receipt means that specific path
was observed. It does not launch a provider, change Windows acceptance, or
substitute for the full concurrent-Run journey.

Use `--case two-run-stop` separately to exercise Cancel and Confirm on an
empty synthetic Run after reopening the owned profile. Cancel must change
neither Run; Confirm must stop only the selected Run. The
`WINDOWS_11_X64_SCOPED_TWO_RUN_STOP_OBSERVED` receipt does not acknowledge a
native provider Stop, since neither Run starts a provider.

Use `--case checkout-recovery` to exercise Run retention and checkout replay
on that separately authorized lab. This case additionally checks the
calling thread's input desktop and a disposable named-pipe round trip.
After an owned profile reopen and scoped Stop, it restores a tracked edit,
a tracked deletion and an untracked file to a fresh unbound worktree.
Replay must not change the stopped Run, its neighbor or either private
runtime artifact. A `WINDOWS_11_X64_SCOPED_CHECKOUT_RECOVERY_OBSERVED`
receipt does not bind a Task, start or resume a provider, or by itself
satisfy M05-T04 or the full mandatory acceptance matrix.

Use `--case quota-model` to check two cache-only model previews in a
fresh profile. It requires the same input-desktop and named-pipe checks.
One synthetic model is supported by the fixture policy and the other is
not; neither preview selects an account. The case reads back both exact
model results and checks that cache, Run state and account preferences
remain unchanged. `WINDOWS_11_X64_SCOPED_CACHE_ONLY_QUOTA_MODELS_OBSERVED`
does not verify live provider login, quota refresh or account migration.

Use `--case smoke-suite` to run all supported scoped cases as one command
on the approved lab. It first checks the checkout-recovery prerequisites.
Each case uses a new disposable profile for the same pinned candidate.
An unconfirmed result does not block independent cases, but a lost host
prerequisite, changed candidate, or uncertain process cleanup stops
further launches. When profile isolation cannot be confirmed, the test
also leaves the scratch directory in place. Inspect it only after
confirming the test profile is offline; do not publish the raw logs.
The report counts scoped cases, not the 89 product criteria; even a clean
suite leaves `windowsAcceptance=NOT_RUN`.

On the approved isolated lab only, append `--preflight-only` to check the
host, visible station, clean candidate, paths and both Orca executable
hashes without creating a profile or launching Orca. A successful receipt
says `WORKSTATION_PREFLIGHT_READY`, with GUI, provider and installed
acceptance still `NOT_RUN`. It does not prove desktop interactivity or
write access to the scratch folder.

Use `--case run-journal` to observe two saved Runs in the isolated lab.
The probe reopens the owned profile, reads A's #1, #2 and #50 labels,
turns the page to verify #2, #50 and #51 with #1 absent, switches to B,
and checks a fresh read after returning to A. It also checks neither
synthetic Run changed. A workstation receipt cannot be substituted
with the similarly scoped Windows Server CI receipt. This case does
not launch providers or certify the full product matrix.

Use `--case bot-memory` to check scoped search and open for a
synthetic Bot in the lab. After the owned profile is reopened and the
memory is read, revoke its fixture access and verify it disappears
without restarting the app. The receipt is distinct from Windows
Server CI and proves neither a real account nor a full acceptance row.

Use `--case bot-memory-delete` only in the same approved isolated lab, with
an input desktop and private named pipe. It reopens an owned profile seeded
with synthetic notes, verifies that a stale confirmation cannot delete,
then checks that a fresh confirmation tombstones only the target. The
neighbor must survive reindexing and restoration of an older checkpoint into
a separate fixture database. The case neither touches existing profiles nor
counts toward the mandatory acceptance matrix by itself.

Use `--case two-run-file-changes` for the local File Changes fixture. It uses
a new synthetic Git repository and two isolated worktrees, reopens the owned
profile at each selection, and checks the exact scoped rows through Windows
accessibility during B → A → B around a synthetic commit in A. The
`WINDOWS_11_X64_SCOPED_TWO_RUN_FILE_CHANGES_ACCESSIBLE_OBSERVED` receipt means
UI Automation marked the exact rows as on-screen. The distinct
`WINDOWS_11_X64_SCOPED_TWO_RUN_FILE_CHANGES_TREE_OBSERVED` receipt means the
exact rows were found in the tree without on-screen confirmation. Neither
is a pixel check, a provider action, or the full concurrent-Run journey.

### Task dependency layers

From an authorized fixture Run, add Tasks whose IDs sort in reverse dependency
order. With the Run selected, confirm prerequisites appear first by dependency
layer, including parallel Tasks at the same layer. A passed review alone must
not clear a waiting dependency: accept the prerequisite explicitly, refresh,
and confirm only its dependents leave the waiting state. Switch to a second
Run and check that none of the first Run's rows are present. A portable
snapshot test covers ordering and rejecting invalid graphs, not the
installed renderer.

The trusted Lead bridge also supports `SetTaskDependencies` before assignment,
using the exact Run version and a new request key. Test a legitimate change,
then try adding an ancestor-to-descendant edge that would create a cycle, a
prerequisite from a different Run, and an edit after assignment. Each rejected
operation must leave the graph and dispatch queue unchanged. This command
does not allow a Human panel to act as Lead.

### Store-bound Lead approval

When the assigned Lead reads the inbox for a verified Run selection, pass the
same `storeInstance` on list pages and details. Copy it into the
`ApproveTaskRequest` payload alongside `requestId` and `taskId`, and use
the generation and sequence from the matching read. A restored database can
preserve IDs and sequence numbers; the previous store's approval must fail
with `STORE_INSTANCE_CHANGED`, even on retry. Read the new selection and
review the current request before approving again.

### Supervisor Task overview pages

The trusted assigned Supervisor can request up to 80 Task summaries per
page (40 by default). Pass the exact `nextCursor` back to
`SupervisorOverview`; do not build one from the newest selected Run.
After a change, restore, or switch to another Run, discard stale pages
and read the first page again. If the host already holds a verified store
selection, include that `storeInstance` on every page and exact `taskId`
read. A replaced store returns `STORE_INSTANCE_CHANGED` before the host
reads provider activity, or discards the result if replacement occurs
during the read. The list does not read native transcripts or infer connectivity.

### Separate Paseo recovery activity from SLP-owned dispatch

For installed M03/M05/M09 cases that cross daemon restart, record the effective
`agents.resumeOnStartup` policy of the exact disposable daemon and use an
observed OFF baseline for SLP-owned retry and Stop. Do not change a production
profile or infer the effective setting from the upstream default. The pinned
[Paseo restart policy](https://github.com/getpaseo/paseo/blob/v0.19.1/docs/agent-lifecycle.md#daemon-restart-recovery)
can independently start work when recovery is enabled and does not promise
exactly-once recovery. A matching agent/session ID or a new turn after restart
cannot stand in for an SLP operation receipt. Separate saved native session
identity from live provider process incarnation: the pinned
[idle-runtime policy](https://github.com/getpaseo/paseo/blob/v0.19.1/public-docs/configuration.md#idle-runtimes)
can release the process without dropping the saved session. If a qualification
case requires live-process continuity, independently observe the incarnation,
or leave that assertion unverified. Record no raw prompt or process identifier
in public evidence. The synthetic adapter test exercises the distinction only;
no daemon restart, real recovery turn, or production settings change occurred.

### Worktree retention in the Task view

For M05-T05 select the disposable Run and press **Kiểm tra lý do giữ worktree** on its assigned Task. Leave a pending Unicode-named file in that allocation, close or stop the Run, and repeat the read. It should report retention without naming files, changing Git state, or deleting data. Switch to another Run with the same Task ID and confirm the first reason clears. In a separate clean fixture, after an authorized host releases the checkout, the panel may report the completed receipt only when the directory and Git registration are absent. An interrupted release remains unverified. Check the artifact export and process-owner records independently; the retention view neither verifies export nor authorizes cleanup.

### Delete one Bot memory record

For M10-T03 use a disposable Bot and select its exact ID in the Orca plugin's `botMemoryManage` setting, then restart the worker. The worker still requires a configured source list for that Bot. Leave this setting unset for read-only operation. Open a current record, select **Xóa ghi chú này…**, then confirm. The selected record must disappear from fresh search and direct open; separately verify a neighboring record stays visible if authorized. Historical opens do not show a delete control. For the negative case, change the source ACL or restore the database between open and confirm. An old confirmation may not delete the record. Finish with the reindex/older-snapshot tombstone checks under the existing recovery procedure. The Linux worker fixture tests the bridge and ownership, stale confirmation and source checks, not native panel input or Windows restoration.

For M11-T02 assign a disposable Task with a required skill, then let its trusted dispatcher check an unsupported runtime or a missing pin. In **Xem lịch sử lần làm**, the Task should show the last skill-check reason while the exact launch remains pending. Check separately that the provider did not start a turn. Correct the pin/runtime and dispatch again: the old blocker must disappear when the effect is claimed, and only a separate readback may report the skill digest as loaded. Stop and restore must not make an old blocker appear current. The portable tests exercise the dispatcher and worker bridge but do not launch an installed provider.

The optional local native preflight reports `transport.windowsNamedPipe` separately on Windows. It uses a fresh authenticated temporary pipe for a one-byte echo with a five-second deadline. This does not contact a running Orca instance or prove that the isolated desktop profile has managed provider accounts. Verify that profile independently before launching provider tests.

A restored checkpoint retains contribution manifests and the last recorded
data version, but does not restore active routes, pending promotion, or
invocation grants. Rehearsal reports how many contributions need review
without publishing a database. After a real restore, independently verify
the contribution's artifact and retained data before preparing and granting
a new activation. A fresh grant belongs to the restored registry, not the
source profile. This local check does not start or certify a native worker.

### Check the local plugin key before an isolated Desktop load

With Orca 1.4.290, development folders can override installed plugins using the
same local key. Do not run `plugin dev load` against a usual user profile
to test Dreaming-SLP. In particular, `local.slp-control` by itself is not a
package or candidate identity. See the pinned [Orca load behavior](https://github.com/stablyai/orca/blob/v1.4.290/docs/reference/plugin-authoring.md#2-load-it-while-you-work).

1. Keep the approved candidate commit, a separately verified stage SHA-256 and
   the pinned Orca CLI and Desktop executable SHA-256 values. With the
   pinned CLI, privately capture `plugin inspect <absolute-candidate-folder>
   --json` and retain its Orca `contentHash` independently of the runtime
   inventory. It is a different digest from the stage receipt SHA-256.
2. Use only the independently identified disposable profile and exact Desktop
   PID. Keep the explicit `--environment local` selector and the same
   profile environment for all runtime commands. Privately capture `status
   --environment local --json`, then `plugin list --environment local --json`,
   then local status again. Any existing `local.slp-control` is a stop
   condition, including disabled or development copies. Leave that profile
   unchanged instead of replacing, disabling, or unloading a plugin.
3. Run `python -B -m scripts.check_orca_candidate_inventory --phase before
   --stage <candidate-folder> --expected-stage <stage-sha>
   --expected-orca-content <orca-content-sha> --expected-pid <pid>
   --expected-version 1.4.290`. Send a private JSON packet on stdin with
   `before` and `after` status envelopes, `inventory` list envelope, and
   `inspect` envelope. Use only successful separately captured observations.
   Proceed only if the checker reports `MATCHED_PRELOAD_READS` and the
   already authorized test profile/PID is still the same.
4. After an approved load, keep the exact successful disk-path-bound load
   envelope. Repeat the inventory/status checks, preserving continuity
   with the same PID and profile. For `--phase after`, include `load` and the
   original `preloadInventory`, and use the original pre-load status and the
   post-load status as the outer reads. A changed digest or ambiguous load
   stays unverified; never fall back to a key-only screenshot.

The checks are read-only comparisons of separately captured evidence. They
cannot authenticate a copied JSON receipt, prove the profile or window is
the one you intended, or certify that any panel or provider ran. Do not
publish private packets, paths, approval material, or plugin inventories.

### Verify the Lead project before focusing its pane

Before exercising the Lead pane control, verify the trusted host readback is
bound to the project in the same durable local Orca launch acknowledgment.
An inventory item with a matching workspace ID but a different project is
not the assigned Lead. A pane record without the original acknowledgment is
not actionable. The panel still receives no workspace, project or terminal ID.

### First-time Runbox repository setup

Dreaming-SLP offers **Đường dẫn kho Git cho Runbox** if the plugin has no saved Runbox repository, even before the Python bridge is ready. Enter the full local path to the exact repository you intend to use, choose **Dùng kho Git này**, and restart the plugin worker. A saved path is not evidence that the worker accepted the repository or that any worktrees exist. The worker still validates the on-disk path and keeps each Run's worktree scope separate. Inspect or change an existing repository through Orca's plugin Settings; the first-run control does not intentionally replace an existing setting.
