# Orca integration evidence

## December 12: browser component and portable negative controls

The [signed Chrome component run](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48892751412)
on `a88bf9b00dce06b6c6a7b1ac573754ae4435a38b` used the staged runtime on
Windows Server x64. In an isolated loopback fixture, two profiles started
empty, kept distinct cookies and local storage across new tabs and reopen,
and refused a competing process for an in-use profile. An unapproved form
never reached the fixture server; an approved form sent once and its receipt
remained scoped to the correct scheduled Bot. The run did not install Orca
or use a real account. The Python runtime, browser probe and browser CI
inputs are unchanged between this candidate and `1afdb8f`, but the Orca
panel, manifest and worker changed. Do not treat the component run as
installed browser acceptance on either revision.

The [portable run](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48965970585)
on `1afdb8ff9700b7ac92c6241af0d472dca79a0aa7` matched 83 synthetic
observations on Linux and Windows, across 78 distinct acceptance rows.
That includes one browser trust-boundary negative control and one
late account-move acknowledgment after Stop. These are partial observations,
not accepted rows. Both default and space/Unicode Windows staging passed
955 Python and 127 Node checks with zero Python skips.

| Candidate | Evidence | Artifact ID | ZIP SHA-256 |
|---|---|---:|---|
| a88bf9b | Signed Chrome with isolated profiles and loopback fixture | 16578501932 | `920d9511e6770803e5505d4bd2825d77e5aedff22ae35572654d2fdf77ac62d2` |
| 1afdb8f | Linux/Windows synthetic fixture comparison | 16613432933 | `fe9b8defe75bb95ba40457e9de412200f73eee58972a0a0c1587e728d2a64fa5` |
| 1afdb8f | Windows staging path parity | 16613472479 | `1fa7479e8b1c7c6c3fde2fcd1ce86abaca34979a7035377cdf54048293cc30c2` |

No mandatory installed Windows 11 x64 Desktop row is closed.


## December 12: exact memory deletion and Runbox evidence

On `a2391cf64f0cb4872b72cbba4ee84d2b75ac0bc6`, the [Windows installer
matrix](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48957265040)
passed 24 of 26 jobs. The [installed Windows Server memory job](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48957265040/job/150578069594)
rejected stale confirmation, tombstoned only the freshly confirmed synthetic
note, and retained its neighbor. Reindexing and restoring an older checkpoint
kept the deletion. The two quota observers did not prove the required UI
results: the native observer did not click without a verified point, and
the scripted observer did not see the exact supported-model result.
The quota observations are not evidence of a failed provider request.

On `9ec5fdffbd8d90d8f310d9a7a89b36b5e124b590`, the [portable run](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48958774167)
passed 951 Python and 127 Node checks with zero skipped Python tests and
identical Windows packages on default and space/Unicode paths. The Runbox
fixture injected storage exhaustion before Git worktree creation. Retrying
the same key yielded exactly one usable checkout without changing the
source or neighboring dirty checkout. The separate platform comparison
reported 81 matching synthetic observations, not 81 accepted product rows.

| Candidate | Evidence | Artifact ID | ZIP SHA-256 |
|---|---|---:|---|
| a2391cf | Installed Server memory deletion and recovery | 16609398230 | `d671c9281e03e52d692f071281e7752aa4346a9a94c1f999326811f8b4308b8c` |
| a2391cf | Native quota observer: no verified clickable point | 16609591690 | `7d736d97696c717561c0a80ca0255a04cef61ad35041df7d271994a6c0032b6c` |
| a2391cf | Scripted quota observer: result unconfirmed | 16609422763 | `5025559250836027c47410c24de818714f2be4fafae5b800a03594bd6e593581` |
| 9ec5fdf | Windows staging path parity | 16610283744 | `3a94ac06e8ee2aadfca8df735ac1a0a81839ba3a84d6b0e53dd62305aecc9013` |
| 9ec5fdf | Linux/Windows synthetic fixture comparison | 16610313769 | `905f58293f71f249d675b045607828d6d1a1cff1fb5b3f71a5e19c6eceecde14` |

These checks apply only to the named candidate and environment. They neither
authenticate a native provider nor certify an installed Windows 11 x64
Desktop; the mandatory installed acceptance count remains 0 of 89.



## December 11: installed CI results are not interchangeable

The [Windows hosted run for e3fb75c](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48759176832)
verified both cache-only quota previews in one Windows Server 2025 x64
installation. Both showed the requested model and did not select an account.
Artifact 16510245625, ZIP SHA-256
`2112628cbcb86bcc29263a3a771eaf0ed9f3908ff47d58b31e00cd66d7beb05c`.
That run passed 18/20 installed jobs; Journal and Bot Memory were unconfirmed.

The [Windows hosted run for ff6ae87](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48760901446)
passed 19/20 jobs. It verified Journal pagination for Run A, isolation when
switching to B, and a fresh read when returning to A. It independently
verified scoped Bot Memory search, open, and permission revocation without
a restart. The exact ZIPs were:

| Check | Artifact | ZIP SHA-256 |
|---|---:|---|
| Run Journal | 16510938771 | `f5abfe4cd4581beff6e2a8cce6f494f91f843b7bda8e02a48a47ae162c014696` |
| Bot Memory | 16509998967 | `0df4257c8feb7904813ae120f20bc21fb8cb54e9712022aaaf68f5b9eb149879` |

The [Windows hosted run for a032749](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48762381974)
also passed 19/20. The quota observer did not catch the pending label or a
matching result before its deadline, even with one guarded keyboard
activation. This is not proof of failed dispatch or a provider issue.
Artifact 16511023780, ZIP SHA-256
`825823575a6a437ef2abb77ee0f9accd8cf74d9d64a213b0ecc4606ff247db20`.

These results must not be combined into a clean run for one commit. The
fixtures did not authenticate a provider or use a Windows 11 x64 workstation.
They do not change the mandatory installed product acceptance count.


## December 12: separate quota observations

On `afa57acc7100ff615a0a2bbf6f5a7746f374dc13`, the
[portable](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48946756047)
and [pinned Linux](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48946756029)
workflows passed. The [Windows installer workflow](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48946756121)
passed 24 of 26 jobs. The two red jobs were independent:

- The native Windows Server observer could not get a verified clickable point
  for the exact button, so it did not send a click.
- The scripted observer checked the installed profile, completed its baseline
  OCR and received the Orca action and settled-capture receipts. It did not
  confirm a rendered model result. Those receipts do not establish that the
  provider failed, that the worker received the request, or that a person
  pressed the button.

| Exact result | Artifact | ZIP SHA-256 |
|---|---:|---|
| Windows path parity: 939 Python + 127 Node, no Python skips | 16604739562 | `8bb3c10b2471ce3f1b3e8b79450e4404fa15e3d56de5141eaa508d926442d782` |
| Windows Server native quota: clickable point unavailable | 16605790731 | `4b6697793d75c09a7e603d9274727991c6a706e089e6dcab38e5e7333af78185` |
| Windows Server scripted quota: supported model result unconfirmed | 16605746008 | `7f15ed7ae4dce9c1287123bbfcddc1ed45810dbfd18bf9254f1538ae046c0458` |

The December 11 pass above used the accessible control's Invoke action, not a
physical click. It remains useful evidence for that one commit. It does not
satisfy either December 12 quota job, prove provider authentication or count
as Windows 11 x64 workstation acceptance. The mandatory ledger is unchanged.

## December 12: private checkout recovery after stopping a Run

On `4c5a980bf77eb54ca983e7a50e96e8538243fd3d`, the
[installed Windows Server x64 retention job](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48947726864/job/150547413560)
also restored the stopped Run's exact Git base and unfinished fixture files
into a fresh, unbound worktree. It rejected the neighbor's grant and the old,
pre-Stop selection. Neither original Run was changed by the recovery, both
private runtime artifacts kept their digests, and the new allocation held no
copied runtime data. This was a private checkout recovery, not a Task
reassignment, provider resume, or artifact export.

Artifact 16605298021, ZIP SHA-256
`da6e1e0c939727343d23260186a59af80967604bb2c8d020aa6955ccedee9925`.
The installed workflow passed 23 of 26 jobs. Both quota observations remained
unconfirmed. The separate ARM64 Runbox setup test stopped before saving
because the Save control was disabled (artifact 16604854407, ZIP SHA-256
`dc5dfa48c6f466b44f305840927788339bf9e310a631d4f09a83dc013aa6fc54`).
Neither result changes Windows 11 x64 workstation acceptance.

## December 12: scoped deletion in installed Orca

On `ad844bcd6ae08ca93cffa848952213d4ac4492cd`, the
[Windows Server x64 installed deletion case](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48924039373/job/150470021371)
held a deletion confirmation open while the source revision changed. The old
confirmation changed neither synthetic note. A fresh confirmation deleted
only the selected note, the neighbor remained readable, and an independent
SQLite read verified exactly one tombstone for the deleted note. The job used
a disposable normally installed Orca profile, not a live provider or a Windows
11 x64 workstation. It did not attempt to restore a checkpoint.

| Exact result | Artifact | ZIP SHA-256 |
|---|---:|---|
| Installed scoped deletion | 16594995298 | `0523f09395a3466a21ceddf7e63b51d0e4b289ba98472264f4bbbc4e8b63f4be` |
| Windows staging parity: 927 Python + 127 Node, no Python skips | 16595371041 | `26c1930cecf188bf7586f8d28585884a98866a6f5731b47c24deb4d1c086bdb2` |
| Installed quota observer: exact click target unconfirmed | 16595595611 | `874b5c569c8ebaec15c86cd7b5a627be66825ba9bfe08d29f7b505dabec8188e` |

The installed workflow passed 23 of 24 jobs. Quota stopped at the
identity check before a click; this result does not show a quota calculation
or provider failure.

## December 12: restored Bot memory and ARM64 File Changes

On `249d2b2361c569957919011af10e377e7782c286`, the
[installed Windows Server Bot deletion job](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48925616289/job/150475257182)
also reindexed after deletion and restored an older checkpoint to a fresh
Unicode-named SQLite file. The selected note remained absent, the neighboring
note remained readable, and the exact tombstone survived. The live SQLite
file did not change during restore.

The first ARM64 File Changes job stopped before interaction because it
could not confirm the desktop identity. One
[retry on the same candidate](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48925616289/job/150480222727)
verified the two-Run file list through the installed Windows 11 ARM64
accessibility surface. The workflow's second attempt passed 23/24 jobs.
Quota remained unverified; neither result substitutes for Windows 11 x64
workstation acceptance or an authenticated provider.

| Exact result | Artifact | ZIP SHA-256 |
|---|---:|---|
| Windows Server: Bot deletion, reindex, and restore | 16595492733 | `cdb06cabb0db77fbaa18981b5c5f65fc8ccc1f18ae9fd8e372fc6c971f06d316` |
| Windows 11 ARM64: File Changes retry | 16595534294 | `8e0f59ed3556d5263265b8a43a0c508d6852c5d3b6d49bad127356a9dc80a1e3` |
| Windows staging parity: 927 Python + 127 Node, no Python skips | 16595854336 | `dcc533ccf9d474ec141c4fa81f5babe9a1be04f51eecec40a9dae235b43e4fee` |

## December 12: worktree retention after stopping one Run

On `131959091f8d840983135b273434112985adeeac`, the [installed Windows Server
worktree case](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48931242423/job/150493764385)
confirmed the dirty checkout stayed after stopping Run A. It released only
the clean checkout of Run B. Both unexported fixture artifacts retained their
digests, and the panel showed only the selected Run's reason. The two Tasks
shared an identifier but their Git registrations and Kernel state stayed
separate. No provider was launched or artifact exported.

Artifact 16597654073, ZIP SHA-256
`9c48e8166d91d184e6d0d5860221a17ae39a99b6220ff2f3a81c16961dfc1a64`.
The exact installed matrix passed 23/25: quota's click target was unconfirmed,
and the 20-Peer case stopped during setup while its neighboring Run creation
was pending. This does not show an incorrect Peer board. The result does not
change Windows 11 x64 workstation acceptance.

## December 12: independent Linux installed checks

On `5c558d677fc0327c5c08e763e5cf36e1431479c4`, the [pinned Linux Electron
job](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48936626120/job/150511379209)
produced separate passing receipts for normal Runbox binding, the two-Run
File Changes accessibility tree, and Journal paging. A prior unrelated
Runbox failure had prevented the last two Linux checks from running.
The revised workflow collects all independent receipts and still fails
if an individual installed case fails. Accessibility tree observations
do not imply physical mouse input or visible-pixel verification.

Artifact 16600264559, ZIP SHA-256
`18b93c26d4236d31c1d26024e1413d0d8b0981032c12811e8599056553035b1d`.
[Windows staging parity](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48936626188)
at the same SHA passed 934 Python and 127 Node checks with no Python skips
on both path configurations: artifact 16600707218, ZIP SHA-256
`db4b9c89ba48e88e5a2c094eafc44b02c7257e6e6b3925554a7fd032933e5eef`.
There was no installed Windows job at this SHA.

## December 12: quota preview stopped before input dispatch

On `c7abe9cb4928719d8aa7d43e1415781fb9075a54`, the [installed Windows Server
quota observer](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48938457405/job/150517374665)
found the scoped preview control but Windows UI Automation did not provide
a clickable point. It did not click or reach the ancestry check. The synthetic
quota cache, settings and profile were unchanged. This does not show a failed
quota calculation or a provider error. The exact installed workflow passed
24/25, with no Windows 11 x64 workstation test.

Artifact 16600489219, ZIP SHA-256
`02ab3871c2b749875e15520627121a401c02ec36ffcd8d587e0b31d781799760`.

## Latest verified CI evidence

These are exact, scoped checks on disposable CI machines, not a release sign-off. The Windows 11 workstation is ARM64, and the x64 Windows machine in CI is Server 2025. Neither is the user's PC or a Windows 11 x64 workstation.

### December 11: Run Journal paging on installed Linux and Windows Server

On `5bcfdea0a07b6d138ed4f34857f6694a311fe536`, Orca exposes each event
number as one accessible label. The pinned renderer regression went
from `# 51` to `#51`. Installed Linux x64 and Server 2025 x64 both
confirmed page boundaries across A → B → A: page one includes #1, #2
and #50; page two includes #2, #50 and #51, with #1 gone. B has only
its own #1. Independent store readback confirmed that reading did
not change either Run. The Linux evidence is the OS accessibility
tree, not a viewport or physical input observation.

| Scoped check | Artifact ID | ZIP SHA-256 |
|---|---:|---|
| [Linux installed journal](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48818156674) | 16538758747 | `9f805dfab341035b21b81d35aa81b3e0851d16bf89ccbec22ce04a1fc7cb0689` |
| [Windows Server installed journal](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48818155893) | 16539937976 | `58f66cf62ef095c7c1e3cd35f20bc4928801429573b558227345b6164efd3da2` |
| [Windows Server same-schema rollback, attempt 2](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48818155893/attempts/2) | 16543366911 | `af00bba0c00a47c667df45f4a4e81a0259cfb9e431dfe4b40e4153074641c0fe` |
| [Windows staging parity](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48818156282), 897 Python + 127 Node, zero skips | 16538138952 | `36b0c94769cdb72f0c37da1749f81e6ff9594d4197f1341961f5b53a3bbd0022` |

Installed Windows CI was 19/20 on the first attempt: the rollback
fixture did not observe Bot creation and never tested rollback. The
same-candidate failed-job retry passed, bringing the combined job result
to 20/20. It rejected an invalid same-schema replacement and retained
new data. This does not identify the initial fixture failure or verify
a migration between different schemas. No result in this batch counts
as native provider or Windows 11 x64 Desktop acceptance.

### December 11: quota model labels on installed Windows Server

On `e452c89b2ebe5e0a04f1cb033ff6d2860a674d77`, the [installed Windows Server x64 quota job](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48732493828/job/149804945075) read both synthetic model results from the normal local-folder plugin. It verified the model name in each result, the distinct supported and unsupported reasons, no eligible account, and an unchanged account selection. The observer waited for an exact result marker before reading the complete owned window. This run does not establish the root cause of earlier accessibility timeouts, does not call the real provider, and does not close installed Windows 11 x64 acceptance. All 20 [installed CI jobs](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48732493828) passed on this candidate.

| Check | Artifact ID | ZIP SHA-256 |
|---|---:|---|
| Installed Windows Server: two cache-only model previews without account change | `16495825618` | `bf465907664714e1dfb93b20fc10fc04d331b51e26adf1aae1992ab7d0b7f7b8` |
| [Windows staging parity](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48732493905): 861 Python and 127 Node checks; zero skips, same package and counts on both paths | `16494718246` | `87b6ab995569262f8a40855f53150f554c45662a1c2cfed7730f107da12bf108` |

### December 11: dispatcher Stop during a blocked telemetry export

On `323d74b31f481d8c79c3e67bd816377792c68205`, each runner completed 20 fresh measurements from the staged Python package. The exporter remained blocked while one of 20 synthetic Peers stopped, 19 remained unaffected, and the eight-record buffer dropped 13 observations. The interval is local Stop Intent through dispatcher receipt, including mock adapter acknowledgment, not a GUI or native provider round trip.

| Runner (4 logical CPUs) | p50 / p95 | Python allocated peak, separate trial | Artifact ID | ZIP SHA-256 |
|---|---:|---:|---:|---|
| [Windows x64, Python 3.12.10](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48728748300/job/149792651232) | 4.051 / 4.630 ms | 129,449 bytes | `16493617792` | `bbaa2ce56247ad10552e6764350b743dbe6dfb36c12c4a23746119ae06b757ff` |
| [Linux x64, Python 3.12.16](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48728748300/job/149792651217) | 4.359 / 4.924 ms | 129,988 bytes | `16494085971` | `071c55a3ced2ea52c4e64db355528092fb0e15b8db68b14d73aa859ac853cb86` |

The allocation peak is traced Python memory, not process RSS. Do not use different disposable CI hosts to rank the operating systems or accept the installed product. The scope is the local dispatcher portion of M14-T04, not an installed Orca test.

### December 11: cold Codex recovery after a synthetic usage limit

On `9057192e0ba48e5efa958636b5224f398f6ebb3e`, the [Windows Server x64 Codex job](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48725988254/job/149783493800) used Codex 0.173.0 in an unauthenticated profile with a model stub on loopback. It completed one persistent turn, observed the exact next turn finish with `usageLimitExceeded` after the stub's single rejection, and verified the source process exited. A new process opened the same native thread, session and workspace, found the earlier successful turn, and completed one distinct next turn. This is same-profile recovery only: no account switch, real quota, provider sign-in, or installed Orca quota-panel check. On `14ebf98`, the normal cold control passed, but the earlier history-based observer did not confirm the synthetic quota failure. The reason the older observer did not confirm it is unproven.

On the separate candidate `c27eb1216644fb6c4d17e9f27675ac7bca64a473`, the [unpacked Windows job](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48722217641/job/149771133353) and [Linux Electron job](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48722217655/job/149771133152) both observed the Run reopen and a single local Bot wake from a saved schedule. That verifies delivery on this candidate, not the cause of the earlier Windows dispatch failure.

| Check | Artifact ID | ZIP SHA-256 |
|---|---:|---|
| Windows Server: cold recovery after the synthetic usage limit, `9057192` | `16492427231` | `97f0c4d110baec3c07300f1eb55a24945220e76755c281097bfeaf0c298b3151` |
| [Windows staging parity](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48725988526), `9057192`: 859 Python and 127 Node, zero skips; same package and counts on both paths | `16492728113` | `cb11c7b18fadf6d3dbee91ff4c161861f7a4d52a50e9d4b4470f475d79837068` |
| Unpacked Windows: local Bot wake after Run reopen, `c27eb12` | `16490544798` | `c74dce797ad5407e6853701721374c668aaef04f62655512e5283fe29342d4a1` |
| Linux Electron: local Bot wake after Run reopen, `c27eb12` | `16491640523` | `9bded2dba12b7ca18cd00c566fbde6aa79441e4e0da3e3855d98dc3577ca5f6c` |

### December 11: scoped Bot Memory on installed Windows Server

The [Windows Server x64 Bot Memory job](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48717200935/job/149754550389) first passed on `aa9ca500e681f86e4abcef1d77ee82ab6dcda295`. The installed local-folder plugin returned the opted-in synthetic note in Search and Open, excluded other sources and the neighboring Bot's note, and denied the next read after opt-in was removed without restarting Orca. The [same installed test](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48718838650/job/149759955614) passed again on `3cac0ad03e56841fa907d981883e732a6876697c`. This proves the scoped read path, not note corrections, deletion, or live provider execution.

On `3cac0ad`, [installed Windows CI](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48718838650) passed 19/20 jobs, including two-Run Task routing and scoped Stop. Installed quota UI did not pass. The separate [unpacked Windows runtime job](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48718838808/job/149759954924) reached the reopen probe, which reported `SCHEDULE_DISPATCH_FAILED`. That failure is distinct from the passing installed schedule job; its cause is unconfirmed. The [Linux runtime workflow](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48718838724) passed both jobs. These checks do not close Windows 11 x64 Desktop product acceptance.

| Check | Artifact ID | ZIP SHA-256 |
|---|---:|---|
| Installed Windows Server: scoped Bot Memory, `aa9ca50` | `16487689111` | `88ea8f7c041b0911d0c1e845af72254e877f8e924b2273f4d37937716ec8a33e` |
| Installed Windows Server: scoped Bot Memory, `3cac0ad` | `16489167475` | `2c6512a52d161569f9cd2f12735a24541d2c13526b0c002b5935d36a70f2238d` |
| [Windows staging parity](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48718838790), `3cac0ad`: 983 checks, same package and counts on both paths | `16490185903` | `a159e2aeba54645348bb368f0c59117afa717a6595a31c72350958ebfb73717c` |

### December 11: saved Bot schedule readback on Windows Server and panel readback on Linux

On `b7b443504158e91ee572b7b4acdcdc8ea3ff1803`, the [Windows Server x64 schedule job](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48708979813/job/149727208024) verified the saved missed-tick policy and next UTC instant on the installed local-folder plugin. The label distinguished the saved policy from the form default. The fixture also confirmed one wake of the intended Bot, pause fencing a claimed occurrence, and resume without replaying the canceled occurrence. The full installed matrix passed 18/20 jobs: the installed quota and Bot Memory UI checks did not pass.

On the separate diagnostic-only candidate `55c2d409e122d267a5902d819e53d58aefa9693b`, the [Linux Electron job](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48711009600/job/149734011553) observed the desktop panel and the normal local-folder plugin in fresh profiles. It passed after an earlier desktop-panel probe failed on `b7b4435`; this does not establish why that earlier check failed or that the issue cannot recur.

| Exact scope | Artifact | Receipt ZIP SHA-256 |
|---|---|---|
| Windows Server saved Bot schedule: exact policy and UTC tick, `b7b4435` | `16485520605` | `e04d4d6df1ad08a0d29083e4b01e3a2043f197a3d181faa195d95e56aea49602` |
| Linux Electron desktop and installed folder panels, `55c2d40` | `16486118854` | `6f8a0ed7f674afca189e0f6a629336844827e2494e9feeb4e7003c6fb98ef475` |
| [Windows staging parity](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48711009608), `55c2d40`: 855 Python, zero skips; 127 Node; same package and counts on both paths | `16485984233` | `12489874a62fd25ff00ccef460f1dfe586e43e90b8fe0163713d652ecf594c4c` |

The installed schedule fixture uses a synthetic Bot and a packaged one-shot scheduler. It does not verify a continuously running scheduler, an authenticated provider turn, or a Windows 11 x64 workstation. **0 of 89 mandatory acceptance rows are closed.**

### December 11: opt-in memory reads through packaged Orca activation

On [`8abda1b`](https://github.com/cocastsu-spec/Dreaming-SLP/commit/8abda1bb5b12aaab5b4e2b50e68d749e6f4b5d93), the packaged activation test searched, opened, and compared synthetic notes from the opted-in source while hiding the neighboring source. The same running worker refused the next read once the private allowlist was removed. The default, malformed, hard-linked, and unapproved cases remained blocked. No write grant was enabled. This test runs the staged worker and bridge with a mocked Orca host; it is not an installed memory panel result.

[Portable CI](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48679201797) passed **973 checks** (846 Python, zero skips; 127 Node), with matching Windows default and spaces/Unicode paths. Parity artifact `16471712779`, ZIP SHA-256 `044b093489af70347e79e20f49bc2254a5c4e331cf6b049b833504556b372a0d`. The [installed matrix](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48679202257) passed **18/19**: its quota fixture timed out while compiling its helper before checking a preview (artifact `16471332125`, ZIP SHA-256 `571346176ab66a180af960baa761008dc2e070e62d7809e7a41cc4ae97062046`). No provider or Windows 11 x64 workstation acceptance was tested. **0 of 89 mandatory acceptance rows are closed.**

### December 10: Bot memory fails closed when its store is missing or replaced

On [`e5c46d2`](https://github.com/cocastsu-spec/Dreaming-SLP/commit/e5c46d293b94f6c4894d811cb53eb4d3211df7c1), the [portable workflow](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48674934020) passed **973 checks** (846 Python, zero skips; 127 Node). The Windows default and spaces/Unicode paths matched the reference package (artifact `16469731438`, ZIP SHA-256 `ab38cdd543429a165ceea20b436d9c8ea1cd6d3a7c3b69bacd4e204754f7cdcc`).

- The mocked Orca panel test verifies that Search, Open, and Compare clear the selected Bot and its old notes when the worker reports a replaced store. Reopening requires an explicit selection. If correction finds the store unavailable, the old note and edit draft disappear.
- A staged bridge test starts with no database and then with a Bot database that has no memory tables. Stale correction and deletion requests fail in both cases without creating a file or changing existing bytes. Separate worker tests still pass valid owner-authorized corrections and deletes, and reject stale confirmations.

Both the [Linux runtime](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48674934035) and [Windows portable runtime](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48674934034) workflows passed. The [hosted installed matrix](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48674934027) passed **18/19**; the quota fixture timed out after returning its supported-model accessibility tree, before it verified the expected preview (artifact `16469885490`, ZIP SHA-256 `6c959ea1821ac95a4c2df2916db38a001f34bf440d1b48150313f55c9532a32c`). This is packaged and mocked-renderer memory evidence, not an installed Orca memory journey or Windows 11 x64 workstation acceptance. **0 of 89 mandatory acceptance rows are closed.**

### December 10: installed Run journal across the 50-row boundary

On [`1a1f826`](https://github.com/cocastsu-spec/Dreaming-SLP/commit/1a1f826537b37799255e52f370a2aecf2b4e7b0b), the [Windows Server x64 journal job](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48661239470/job/149562414676) read a seeded Run’s first 50 events and crossed to event 51. The panel exposed boundary labels #1, #2 and #50 on the first page and #2, #50 and #51 after reading the second; #1 was then absent. Run B did not expose A’s boundary labels, and switching back to A restarted the read. The fixture independently checked both saved journals and verified neither Run changed. Artifact `16462073502`, ZIP SHA-256 `82607aa2dfd94876cfcfb0c9d94432506e29446f3397aadfa8d8a4aa017fd921`.

The [portable workflow](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48661239526) passed **971 checks** (844 Python, zero skips; 127 Node), with matching Windows default and spaces/Unicode staging paths (artifact `16461993983`, ZIP SHA-256 `eef549670fe436a05fff5eaaf8dfd514e4eb6b780fd7f3ff53dc7dfd25ae49d4`). The installed workflow passed **18/19** jobs; the separate [quota UI check](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48661239470/job/149562413595) timed out after obtaining its accessibility root, before confirming the window or preview. This is scoped boundary readback, not an input latency, authenticated-provider, or Windows 11 x64 workstation result. **0 of 89 mandatory acceptance rows are closed.**

### December 10: isolated Run journal and ARM64 Stop

On [`3cd3604`](https://github.com/cocastsu-spec/Dreaming-SLP/commit/3cd36040336a4c677c620161a2c76091351c35f7), the portable and Linux runtime CI workflows passed. **971 portable checks passed** (844 Python, 127 Node, zero skips); the default and spaces/Unicode Windows staging paths matched. **18/19 hosted Windows installed jobs passed.**

| Scope | Exact workflow and artifact | Receipt ZIP SHA-256 |
|---|---|---|
| Portable tests and package parity | [Portable](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48655846628), artifact `16461191441` | `c52c532ae8afa5074f6c74877ccec48aaf6c5a0bbb60824468faf792ea684990` |
| First journal page follows Run A → B → A on the normal-folder plugin, Windows Server x64 | [Run journal job](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48655846684/job/149543302814), artifact `16460186284` | `824486587676eea92f06dfeb6106033d4c5fa656e5fc5da1e2728a4bbc2ec7ad` |
| Cancel unchanged; Confirm stops only selected Run with no native launch, Windows 11 ARM64 | [ARM64 Stop job](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48655846684/job/149543302468), artifact `16460437717` | `e3249f639861b91ac4353ec6d187b33ea7517c0eb994789cef62009e805d1325` |
| Cached quota UI timed out after its first supported-model read returned | [Quota job](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48655846684/job/149543302536), artifact `16460671759` | `68e319de058ced6791c7e355689355fcab266221fd6cb4cf2ae7411fd670a12d` |

The journal check also passed on [`d43f1d5`](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48653945596/job/149536536681) (artifact `16458398244`, ZIP SHA-256 `788bc777bc7a4fcb305aee3122a9dd1bf3ae3a6a9fd7cade7418bfba1779a111`). It verifies scoped first-page labels for seeded Runs and no writes to either Run, not live store replacement or later pages. A mocked regression separately covers clearing the old selection when a journal read or gap recovery reports a replaced store.

On `d43f1d5`, the ARM64 Stop capture had pending requests after Confirm. The probe on `3cd3604` can read the panel once with no actions in that case and still requires the exact durable Stop receipt and unchanged neighboring Run. The passing receipt does not establish that the extra read was needed. Neither Stop case proves active-provider cancellation. No authenticated provider or Windows 11 x64 workstation was tested; **0 of 89 mandatory acceptance rows are closed.**

### December 10: whole-Run Stop on installed Windows Server x64

On [`53d0585`](https://github.com/cocastsu-spec/Dreaming-SLP/commit/53d0585810b509ce23497b9b2bd07d46c4854524), **969 portable checks passed** (842 Python, 127 Node, zero skips), and **17/18 installed Windows CI jobs passed**. The Windows default and spaces/Unicode staging paths matched.

| Scope | Exact workflow and artifact | Receipt ZIP SHA-256 |
|---|---|---|
| Package and test-count parity | [Portable](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48642608959), artifact `16455695755` | `be65d433e4ab3f8f1132d6d6354b99a185412398903a5e13e9e1757c44fdd64a` |
| Normal folder plugin: Stop with two Runs, on installed Windows Server 2025 x64 | [Stop job](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48642609019/job/149495980031), artifact `16453054392` | `9db2e3fe20bdd40c2562332a766dab69949fb70ecff4a3dcf112c25e25ceb9b8` |
| Quota UI timed out before the accessibility window was verified | [Quota job](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48642609019/job/149495980127), artifact `16452739622` | `8ce7cebcada4f8e5a158fb8754e4e577bdeb7afd4d1e8dba909cbacc0a6668e5` |

The installed Stop fixture observed that Cancel left both Runs unchanged and Confirm fenced only the selected Run, with no native launch to stop. This is separate from the installed Peer Stop loopback and does not prove active-provider cancellation. The quota timeout did not verify a preview or diagnose the cause. No Windows 11 x64 workstation or authenticated provider was tested; **0 of 89 mandatory acceptance rows are closed**.

### December 10: verified Run selection and full installed CI matrix

On [`40f6c6e`](https://github.com/cocastsu-spec/Dreaming-SLP/commit/40f6c6ed4e10d0673b9d11d7bccdcf1368d1b952), Linux and Windows CI completed: **967 portable checks** (841 Python, 126 Node, zero skips) and **17/17 installed Windows CI jobs**. The Windows default and spaces/Unicode staging paths matched.

| Scope | Exact workflow and artifact | Receipt ZIP SHA-256 |
|---|---|---|
| Package and test-count parity | [Portable](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48625066092), artifact `16446425057` | `d2bb592bb881425139bc90d31d5a1a5dec8357cfba685bf2a1269db6d7e1be24` |
| Windows Server x64 installed Goal UI, four exact sequenced fixture states | [Installed matrix](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48625065994), artifact `16444458111` | `3e2b2a5a4671ffdf35c59cfcdf912a1c40bb458557640068d5f9f1eee9c91984` |
| Windows Server x64 installed quota UI, both expected synthetic-cache decisions | [Installed matrix](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48625065994), artifact `16442963667` | `01a598e650673a08e22c90b7e41fe8ab67c137c79b76fe86a91cceddc4372699` |

The [Linux worker](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48625066045) and [portable Windows worker](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48625065946) also passed. A separate mocked panel regression verifies that an explicit store replacement during File Changes or Goal Status clears the old selection and Stop controls. The installed passes did not induce a store replacement during those reads, and the successful quota sample does not explain the earlier intermittent timeout. No authenticated provider or Windows 11 x64 acceptance row was verified; **0 of 89 are proven**.

### December 10: Stop Run does not stop the same assignment twice

The [portable workflow for `d2a9a06`](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48603045984) passed **840 Python + 125 Node** with no skips. Both Windows staging paths used the same package and test counts (artifact `16433531372`, receipt ZIP SHA-256 `38a26b4207592d7a8e4a05da6a7619bd53f94ea713d08054f3750f4c4f71e739`). With a trusted fixture adapter, Stop Run no longer sends a second request to a previously confirmed stopped assignment. Another assignment for that same Peer still receives one stop request and requires its own readback.

The [installed matrix](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48603046364) passed **16/17** on disposable Windows Server x64 and Windows 11 ARM64. The separate quota case obtained the accessibility root but timed out before verifying the window (artifact `16433751372`, ZIP SHA-256 `0a4182f2639024c7484ffd92d32e0f04d03483e37b1a448d6407ed46ce42df30`). No quota preview result or live provider was observed. The Stop deduplication fixture and these CI runs do not close any Windows 11 x64 desktop acceptance row.

### December 10: interrupted form recovery and stale Peer activity

| Scope | Exact CI result | Receipt ZIP SHA-256 |
|---|---|---|
| E07 portable sender-process loss fixture, commit `5771fd6` | [Windows and Linux](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48595653122), artifact `16430030355`: 839 Python + 124 Node, no skips | `26cdf9bb42f9f89d6c859ecc3d7ab779419757910bced8a8eb8f15127f50ea18` |
| E09 activity reducer fixture, commit `60d27c9` | [Windows and Linux](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48598054698), artifact `16428839782`: 839 Python + 125 Node, no skips | `8e9f058a02850aa163cf330d92071eee45901af57a1f4d47d239d813e2ebe4cf` |
| Installed Orca regression matrix, commit `60d27c9` | [Windows Server x64 and Windows 11 ARM64](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48598054713), 16/17 jobs passed. Artifact `16431190014` is the failed Server quota UI receipt. | `08898f80745f277cc23bac8b1eb15e9f2915c59a71170371cc98eebda633618a` |

- **E07:** The sender exited immediately after a separate synthetic receiver committed, before the sender settled the form permit. Reopening showed one outstanding claim. Stop Run recorded it as uncertain, removed the token and did not resend. The receiver had exactly one row, without a uniqueness constraint that could mask a repeat. This uses no real form endpoint or browser UI.
- **E09:** With 20 synthetic Peers, a higher event cursor no longer lets an older assignment attempt replace the newer row or turn its pulse back on. The same guard rejects an older-attempt snapshot. This tests the reducer, not delivery of live provider events or latency from installed UI input to acknowledgment.
- On the latest installed CI run, the quota fixture verified the window identity but timed out before verifying the model input. It did not observe a Preview submission or result. The timeout is an unresolved CI observation, not proof of a quota-policy or provider regression.

Both Windows staging paths (default and spaces/Unicode) matched their reference packages. These workflows ran on disposable hosts; no authenticated provider, live E09 stream, or Windows 11 x64 desktop acceptance was verified. **0 of 89 mandatory acceptance rows are closed.**

### December 10: scheduled Bot and Chrome integration fixture

At [`c7a2620`](https://github.com/cocastsu-spec/Dreaming-SLP/commit/c7a26203a039b9772bd20b207994aa19ac45a693), both component and portable CI workflows passed. The Windows default and spaces/Unicode paths produced matching packages and test counts: **827 Python + 124 Node**, with no skips.

| Verified check | Exact workflow and artifact | Receipt ZIP SHA-256 |
|---|---|---|
| Windows Server x64 signed Chrome, using the staged plugin and disposable profiles | [Browser component](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48555210760), artifact `16410761264` | `b7d38476adef0e500d6ff6d7ca40300ae90a88b39246a4b4c16d7257efe87f4b` |
| Windows staging parity and 951 portable checks | [Portable](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48555210674), artifact `16411037031` | `6d7f40b03aedc12439dbe2d18907819fc805c62f8b9081e5d050dd509950f8d6` |

- One scheduled Run used the exact reviewed skill pin and selected one of two same-name local MCP tools. The other tool was not invoked; revoking the selected grant blocked a further call.
- An unapproved submission did not reach the test server. A one-time approval allowed one loopback form post. The exact Run retained a confirmed receipt, the intended Bot recalled it after reopening, and synthetic reviewers and Lead closed that same Run with the MCP, form and skill evidence.
- An independent signed in-process webhook created one separate Run even when delivered again. The new Run did not inherit the old skill pin, the scheduled result remained unchanged, and the neighboring Bot did not wake.

This is partial E05 evidence: signed Chrome and local stdio were real, but the form endpoint and webhook were fixtures, the review participants were synthetic, and no installed Orca product workflow or authenticated provider was used. E05 remains **NOT_RUN** for Windows 11 x64 desktop acceptance. **0 of 89 mandatory acceptance rows are closed.**

### December 10: 949 portable checks and 17 installed Windows CI jobs

On [`9bb14f8`](https://github.com/cocastsu-spec/Dreaming-SLP/commit/9bb14f8c5e7c89f42bdda57d4e5e6397f865dd69), all four workflows passed, including all **17 installed Windows CI jobs** and **825 Python + 124 Node** portable checks with zero skips. The Windows default and spaces/Unicode staging paths matched in package and test counts.

| Verified check | Exact workflow and artifact | Receipt ZIP SHA-256 |
|---|---|---|
| Windows staging parity and 949 portable checks | [Portable](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48531062454), artifact `16400170892` | `256b34e28e66cd7ad7feb53e62e27a0558c29fee0c892e1e9a96bfa3b3324190` |
| Windows Server x64 installed quota panel showed both expected cache-only previews | [Quota job](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48531062569/job/149098284780), artifact `16397204674` | `ca15b5fc5a8c7cce5705a4994ff49be55f61b2529f56168b28232ddf91b39c5b` |
| Windows Server x64 installed review history read back exact commit labels after Run A → B → A | [Review history job](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48531062569/job/149098285223), artifact `16398932262` | `65f40a34c057b53787df3d266b4290d14dfc5ba727117a73252535361cd18d6f` |
| Linux x64 installed plugin panel and scoped two-Run Task, Stop, and File Changes checks | [Linux](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48531062499), artifact `16399985728` | `060988d466779784fc08c6711a92427b4253654fe59332952078b92f41782382` |

The quota check used synthetic cached data and did not change accounts or call a live provider. The [previous Windows run](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48529138729) timed out after its first supported-model accessibility read returned. The new success confirms the observed path for this run, not a fix for the intermittent timeout. The review-history check read labels from fixture Runs; it did not execute a new native provider review. **0 of 89 mandatory product acceptance rows are closed.** A clean Windows 11 x64 desktop installation and live-provider end-to-end evidence are still missing; neither Windows Server x64 nor Windows 11 ARM64 CI is a substitute.

### December 10: 937 portable checks and 16 installed CI jobs

At [`ba22c42`](https://github.com/cocastsu-spec/Dreaming-SLP/commit/ba22c42feaa3d7eded85a35edfd90b0a98517339), all four workflows succeeded, including **16 of 16** installed Orca jobs and **813 Python + 124 Node** portable checks without skips. The Windows default and spaces/Unicode staging paths matched the reference preview package and each other.

| Verified check | Exact workflow and artifact | Receipt ZIP SHA-256 |
|---|---|---|
| Windows staging parity and 937 portable checks | [Portable](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48493490039), artifact `16375727489` | `fb28fc43ebe970e1bceb9752773c93b9dbfa0fe5093028a2c5a02f9bf08ca23e` |
| Windows Server x64 installed panel displayed both quota preview results | [Installed quota job](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48493490051/job/148969910596), artifact `16376230925` | `555d570dcd7592ed873ef6d3673f1e7b656a8bf703f11235a81d0b66ee749e2f` |
| Windows Server x64 installed Bot schedule previewed, saved, paused and resumed | [Installed schedule job](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48493490051/job/148969910829), artifact `16376691294` | `e6b54035df9750ab5a55a86ddfb4cf6e20f73d4633e521ef3af580a1d862a7b4` |
| Linux pinned Orca renderer cleared stale memory after a rejected correction using a mock host | [Linux runtime](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48493489993), artifact `16374874373` | `6920b7245ce2110b8829b7b46783324e48b2bfd7b99b1d4d1e9720e87d1fdfa7` |

The quota panel readback used synthetic cached data with no account change or live provider call. The preceding [`81bf7a2` installed run](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48490871159) timed out after submitting the supported model without confirming the result. The new pass establishes that the UI path was observed on this candidate, not why the prior run timed out or that it cannot recur. Bot schedule readback verified one wake, fencing of an already claimed old generation, and a fresh wake after resume without backfill. No Windows 11 x64 workstation, real provider account, or full installed product acceptance row was verified. **0 of 89 mandatory acceptance rows closed.**

### December 10: 935 checks and checkpoint integrity

The [portable workflow for `b352553`](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48471290983) passed **811 Python + 124 Node checks**, zero skips. The Windows default and spaces/Unicode paths matched the Linux preview ZIP SHA-256: `fdbc00644f5149a22db0a203d2112eab1c0b458396ec5622f597e9bd682237d1`. The checkpoint regressions cover a missing core table, missing or orphaned journal events, and lost or mis-scoped command receipts. Those cases reject the backup rather than publish an incomplete restore. These are portable regression checks, not an installed desktop migration test.

| Verified check | Exact workflow and artifact | Receipt ZIP SHA-256 |
|---|---|---|
| Windows staging parity and 935 checks | [Portable](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48471290983), artifact `16366048621` | `654d43207fddb54fecf4b72abe97e9efbaad5c132ac9e5d285f868ec8d8a24ff` |
| Windows portable development worker returned both synthetic quota decisions | [Windows portable](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48471290986), artifact `16365871990` | `991cfe7b3c5395dcc1a0d33b7c12ae2beb18a4afe2bd5d22c41f509c49044d54` |
| Installed Linux File Changes kept two Runs separate in the accessibility tree; the Linux development worker also returned both quota decisions | [Linux](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48471290907), artifact `16367080626` | `229d068e11000a0e72cf4ff7ef7a19991a73355bc95a461140044e878655f868` |
| Installed Windows Server x64 same-schema plugin rollback retained the intervening Bot data | [Installed](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48471290939), artifact `16366651355` | `3fe9b94cb63daa360e8c968a34f2e9a6a5b2518c57a72c34af2755871c01bfb1` |
| Installed Windows Server x64 quota UI did **not** confirm the supported-model preview | [Installed](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48471290939), artifact `16364629278` | `f27f1897b4465ca0306d0a4afdeb0a7eb062e2fb553e4645716c0fcb8957633a` |

The installed matrix passed **15 of 16** jobs. The quota UI receipt obtained the accessibility root but timed out without confirming the model edit or displaying a preview. The two worker passes used synthetic data and do not close this UI case. No Windows 11 x64 workstation, real provider account, or mandatory installed product acceptance row was verified by these checks. All 89 full acceptance rows remain open.

### Earlier December 10 checkpoint: quota, File Changes, and recovery

The [portable workflow for `d8ad556`](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48444484546) passed **798 Python + 124 Node checks**, zero skips. The Windows default and spaces/Unicode paths produced matching 55-file payloads and the same preview ZIP SHA-256 as the Linux reference: `79cae527ca98f9507c99982d06a99884105680c28a6786da50258bd771a90620`.

| Verified check | Exact workflow and artifact | Receipt ZIP SHA-256 |
|---|---|---|
| Portable package parity and 922 checks | [`d8ad556` portable](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48444484546), artifact `16353424992` | `5bd98bfa1620e2a128cc3788ba25146e99ac5042595cca2005a39d5296278504` |
| Pinned Linux Orca Electron dev worker returned both exact quota decisions | [`d485cf3` Linux](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48424480210), artifact `16342389554` | `970e677ad22ab02ae570efceb404c740c6a5df7e7ad168293a8010333b5c0641` |
| Pinned Windows Server x64 Orca portable dev worker returned both exact quota decisions | [`a79ca8f` Windows portable](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48426147375), artifact `16346330308` | `9b924c45fd10ce24672dc54ccd57e610f90e582685b2ff1314ed8ae4e7fd173c` |
| Normally installed Linux plugin read exact File Changes rows after reopening independent Runs | [`2b0c6d6` Linux](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48429398761), artifact `16347328244` | `55a27d0c326e96d9755acb33395f1e7437538f7bf40b8b2017490b9b8b9936d6` |
| Checkpoints refuse an oversize database without publishing it, including growth during backup | [`d9ba5b9` portable](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48420825913), artifact `16342023045` | `f224ee53a4a61b856ae91092ccc3973b3cf3d865b3983d5a0e2119a2a9d9fb21` |

The quota worker used a synthetic profile. A configured model with stale quota and a model absent from the policy both returned no eligible account, with different exact reasons. Neither call refreshed credentials, reserved an account, or moved a session. That does not establish that the installed Windows panel displays the result.

The [installed matrix for `d8ad556`](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48444484463) passed **14 of 16** jobs. The isolated quota-model case did not observe the expected supported-model result (artifact `16354360407`, SHA-256 `152fa5b8874072265a0b84ef1410f0719139e6cde36d25fc3f78a29567f3a2ae`). The Server File Changes accessibility case also failed on this commit (artifact `16352873477`, SHA-256 `80f91279f2725ceed59828f0a194994beedf3f4897a34cafb5395182adb37feb`); the ARM64 case passed. No installed Windows 11 x64, live provider, or full product acceptance is claimed.

### Verified preview archive to installed folder

At [`0118a0e`](https://github.com/cocastsu-spec/Dreaming-SLP/commit/0118a0ebfbb62434ce220d904029040657e1a923), clean Orca 1.4.290 CI profiles installed a normal local folder built solely from verified preview ZIP bytes. Each recorded `VERIFIED_ZIP_TO_LOCAL_FOLDER` and rejected installation with missing or stale approval before approving the exact folder. The folder plugin panel was observed on all three platforms; this was not a native provider test or a claim that Orca installs directly from ZIP.

| CI host | Workflow run | Artifact ID | Receipt ZIP SHA-256 |
|---|---|---:|---|
| Windows Server 2025 x64 | [Installed Orca](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48380808454) | 16324035471 | `3834b29462d559c966c5973853834a4aa52c74023e1697981b4ca452b9a6e0c6` |
| Windows 11 ARM64 | [Installed Orca](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48380808454) | 16323384216 | `303f4a1395527792a2ae93acee4d1c7f70e626bafff61882d8fc2f681fd769e9` |
| Linux x64 | [Installed Orca Electron](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48380808570) | 16322514969 | `610b5dc01b6f68fb53c3ca17743d1298fce92fc7b660a96929b8980fab5a32ce` |

The [portable workflow](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48380808489) passed 786 Python and 124 Node checks, with no skips. Its Windows parity receipt (artifact `16323179911`, receipt ZIP SHA-256 `4cf238c35c11650dbc3eb14c7c77576cb9415f16475dd15cb7f39b413078863c`) records 55 payload files plus the manifest and the same preview ZIP SHA-256 across Linux and both Windows paths: `cf934f2c39821336800db21c438032cb7098e7b7aac9d5d423ecac024d50777f`.

The installed Windows matrix passed 15 of 16 jobs. The separate unsupported-model UI check did not confirm the displayed result and did not attempt ZIP installation. Windows 11 x64, native provider sessions, and the 89 full product acceptance rows remain unverified.

### Other scoped CI evidence

| Evidence | Verified result | Exact receipt |
|---|---|---|
| Windows Server 2025 x64: installed Lead jump default guard | One click on the selected Run reported that the host had no configured Lead window authority and did not change either Run. The same installed job then observed all four Goal Status states. This checks the stock guard; native pane and keyboard focus were not run. | [`1c6c55d` installed matrix](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48330492554), artifact `16300540205`, ZIP SHA-256 `80057bdc4c87756187aa724e4f17b4ab9fd3583852566ed7399b7a4e1cca44b5` |
| Windows Server 2025 x64: two open Chrome profiles and isolated Runbox children | A scheduled Run and an independent Run each used a separate Chrome profile and Git worktree. While both profiles remained open, each isolated Python child edited the same relative path with distinct bytes and wrote a separate data marker. Cookie and storage readback stayed isolated, and the base checkout stayed unchanged. This is a staged component check, not installed Orca, an interactive desktop input lease, or a live account check. | [`c31dbc3` browser workflow](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48332911557), artifact `16300072650`, ZIP SHA-256 `48b6eb199b76d88e9a25f694967e91b810b2a660d4ad25495a77c0aa5e7605db` |
| Windows Server x64: scheduled Bot, Chrome and memory | In an isolated signed Chrome fixture, a Run created by the scheduler sent one explicitly approved loopback form. The exact form receipt was stored for that Bot and read after reopen; an adjacent Bot could not read it. This is a component fixture, not a production browser, Orca panel or account login. | [`86dc0b9` browser workflow](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48318571985), artifact `16293291713`, ZIP SHA-256 `b996272e3d00cf7285b29bd3a19580deae1b799f82a5f5968ffda3229de94839` |
| Windows Server x64: pause and resume Bot schedule | Installed Orca previewed, saved and paused a synthetic schedule. Pause fenced an already-claimed attempt without stopping the older Run. After Resume, only the next simulated due time woke a new Run. | [`3f87e72` installed matrix](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48302115746), artifact `16284657386`, ZIP SHA-256 `371c5c6ded5a79001ba907b2625dbb7424bb7b5d651e8769a3ab24e02ded2d7d` |
| Windows Server x64: same-schema plugin rollback | Orca rejected an invalid synthetic manifest; the equivalent-runtime 0.1.1-to-0.1.0 reinstall retained a Bot written after upgrade. It is not a production migration rollback. | [`6d2f877` installed matrix](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48304140206), artifact `16285104380`, ZIP SHA-256 `156155fc622baa649d33d75b81ac5c4f29a1031805ec7244a4007c5d75554085` |
| Windows Server 2025 x64: Goal Status on installed Orca | After reopening the disposable profile, the selected Run showed four distinct sequenced states: awaiting independent verification, verification failed, verified awaiting Lead, and completed. The fixture's adjacent Run stayed unchanged. This is an accessibility-tree read of seeded test states, not evidence of a real provider turn or physical input. | [`8eed17c` installed matrix](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48286892906), artifact `16275570689`, ZIP SHA-256 `944878712ffacba69c808b439ce1c28c58ac77fea3614c3aa9f91f6d0ed36f05` |
| Windows Server 2025 x64: installed Orca Stop Peer | In the reopened normal folder plugin, Windows accessibility confirmed the selected Run and Peer. Cancel changed neither Run. Confirm interrupted the exact active Codex turn, its fixture process exited gracefully, and the neighboring Run's Peer finished the original turn. The panel read back the exact `STOPPED` row and no longer offered Stop for that Peer. Codex used a local fake model; no physical input, real provider account, or shipped native Stop adapter was tested. | [`9b8b49d` installed matrix](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48276430164), artifact `16270825873`, ZIP SHA-256 `d3c3a5b79ef8459a88e1edbc0cd613f6e8575939eac66c0a91b418e2562fee94` |
| Windows 11 ARM64: focused File Changes on the normally installed plugin | All four scoped reads were reported onscreen by Windows accessibility, with the correct Run, Task, attempt, Git counts and filenames. Committing Run A did not change Run B or the base checkout. The probe does not check painted pixels or physical input. | [`ab695fc` installed matrix](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48236701691), artifact `16253351174`, ZIP SHA-256 `47bf51e18159470493eb2999eea85649d193f016801443cfce4819a69449e0ca` |
| Windows Server 2025 x64: focused File Changes on the normally installed plugin | All four scoped reads were reported onscreen by Windows accessibility. Committing Run A did not change Run B or the base checkout. This is Server CI, not Windows 11 x64 workstation acceptance. | [`9b86f5c` installed matrix](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48240459970), artifact `16254023541`, ZIP SHA-256 `d24e6356a807bcf04a45c1d2ebfbe979d6e3df132fa006e7d37548ceb8f39d94` |
| Linux x64: focused File Changes on the normally installed plugin | Four exact scoped reads via the accessibility tree after three same-profile reopens. The Git commit in Run A left Run B and base unchanged. Tree only; no viewport or physical input claim. | [`e020a86` Linux workflow](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48244471021), artifact `16256605296`, ZIP SHA-256 `5b3357b10af37dfcb6a9d879ab10e38c008b2b6110047f21461415e3d0430eab` |
| Linux x64: Task and Stop on the normally installed plugin | After restarting Orca with the same profile, one task reached the selected Lead and left the neighboring Run unchanged. In a separate fixture, Cancel left both Runs unchanged and Confirm stopped only the selected Run. No native provider had launched. | [`8532279` Linux workflow](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48231021197), artifact `16250252977`, ZIP SHA-256 `d820966c98d6fe5c195d87bc0d27bcc449fe474a3707df1941ff4c91f81908f0` |
| Linux x64: Runbox repository setup | The normally installed plugin saved an exact Unicode Git folder path. Its replacement worker read the same settings and made an empty repository-bound Runbox root without changing fixture Git or creating a Run. This was a worker restart, not a Desktop reopen. | [`c7943df` Linux workflow](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48238496144), artifact `16253871494`, ZIP SHA-256 `7ce61b15e16dbd55ad6691b9c67bd8df9fee386bd35b2c08c9b2eb8bb4b6568f` |
| Windows staging parity | 759 Python + 123 Node checks passed, zero skips. Default and spaces/Unicode paths staged the same 53 verified files. | [`8eed17c` portable workflow](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48286892897), artifact `16275766018`, ZIP SHA-256 `07fe27fab2fb32e3bb2c21b7fd2e1552119ac72eb21b1e8179c5ae43f7381428` |

The separate [`c31dbc3` portable workflow](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48332911563) initially reported one Python error in the loopback form oracle on the Windows Unicode-path job. The failed-jobs retry passed. Parity artifact `16299868623` (ZIP SHA-256 `3a87a4ea4035b51aec75043128c09a46fabdb1bbafed06ebec398f65f73b3edf`) records 776 Python checks with no skips, 123 Node checks, and matching 55-file packages for both paths. The receipt did not record the underlying exception, so the retry is not a root-cause diagnosis.

All ten jobs passed in the `ab695fc` installed matrix. Its File Changes receipt explicitly reports `TWO_RUN_FILE_LIST_ACCESSIBILITY`. The earlier [`3ec6e62` installed matrix](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48232809624), artifact `16249999740` (ZIP SHA-256 `01de6db659ae343b43a328ccd80cccd10491408f48e439c33e63dbbf93e9bf3b`), reports `TWO_RUN_FILE_LIST_TREE_NOT_VIEWPORT` instead. Windows accessibility visibility does not prove every pixel or the full width of a row was unobscured. Windows 11 x64, live provider sessions and the [89 full product acceptance rows](acceptance.md) are still unverified.

## Earlier checkpoints

Verified checkpoint: [`9c43fc7c6ea8c3e86a031623911041af788a3312`](https://github.com/cocastsu-spec/Dreaming-SLP/commit/9c43fc7c6ea8c3e86a031623911041af788a3312), on `dots/cross-platform`. Orca version: **1.4.290**.

**Not an installation sign-off.** Linux CI installed the pinned Orca package on a disposable runner. Windows Server CI ran Orca from the pinned setup payload **without installing it**. Dev plugins used fresh test profiles and synthetic repositories, tasks, peers, and Bots. No production profile, provider login, provider turn, or provider cancellation was tested.

| Check | What was verified | What remains unverified |
|---|---|---|
| Portable suite | 678 Python + 119 Node = **797 checks**, no skips. Windows normal staging and staging from a path containing spaces and Unicode produced the same package and counts. | A Windows installer or production profile. |
| Panel display | The live panel rendered and settled in the Orca desktop app on Linux and in unpacked Orca on Windows Server CI. | Human clicks, keyboard input, and registration in a clean end-user Windows installation. |
| Task handoff | A configured worker created and read back a Run, then passed one idempotent request to the assigned Lead's inbox. Reading the Lead inbox as the wrong role was denied; the fixture path round-tripped without being opened. | A native provider receiving or acting on the task. |
| File Changes | Two Runs used the same repository and task ID but different worktrees. A read of A, B, then A stayed scoped. A commit in A did not change B; stale or unknown selections were denied. | The same interaction via a user's installed Windows panel. |
| Stop Peer | A launch that had not been sent was blocked for the selected Peer only. After a synthetic launch was claimed but delivery was unknown, Stop stayed pending, a late confirmation was rejected, and replay did not change either neighboring Peer or stop the Run. | Stopping a native provider process that is actually running. |
| Reopen a Run | Restarting the configured Orca plugin worker kept the same selected Run. Rotating the test store's identity made the previous selection unusable. Explicit reselection recovered the same Run and history without creating a duplicate. | Restarting the installed Desktop, restoring actual data, or continuing a native provider session. |
| Goal Status | One committed request changed only its own Run to waiting for the Lead. Old sequence and old database selections were rejected; explicit reselection showed the same committed progress without reporting completion. | Human interaction with Goal Status in an installed Windows app. |
| Scheduled Bot wake | The Orca worker previewed and saved a schedule for one synthetic Bot. A packaged one-shot scheduler run at the fixture's due time created one Run and spent one budget unit. An early tick, wrong Bot, and replay created nothing; the neighboring Bot stayed unchanged. | An unattended scheduler on Windows and a real provider turn. |

## Exact receipts

Each linked run is for the checkpoint above. Artifacts are GitHub Actions ZIPs and may expire. The hashes identify those ZIPs, not an installer or a signing certificate.

| Run | Artifact ID | ZIP SHA-256 |
|---|---:|---|
| [Portable checks and Windows staging comparison](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48140195281) | `16205241237` | `8fbe2b44851649bd6029dc81830a44bffef1767743492f3a70bf9feeba8266a3` |
| [Linux Orca worker and live panel](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48140195297) | `16205065396` | `9d25b1ca5206ebb9ff82e6d808525f614ee7b2c92102d8bdc1a346a61045a518` |
| [Windows Server portable Orca worker and live panel](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48140195152) | `16205180500` | `20d495f9ed50aaa392d5e586751493bf94fc700f5944309cd91a7520631317b8` |

The prior [`8eed6fa` checkpoint](https://github.com/cocastsu-spec/Dreaming-SLP/commit/8eed6fa1ec3bc4ab53b829ef54130e9806b0b3a6) passed the portable suite but failed the real Orca replay on both operating systems: an already-pending Stop returned a non-JSON proof value. The [correction](https://github.com/cocastsu-spec/Dreaming-SLP/commit/adc86aa64151081f9e5c987d496c7c3b2b688b40) omits proof until it exists. The new regression distinguishes pending from verified stop without promoting a provider cancellation.

## Windows 11 ARM64 installation smoke

In a separate [Windows 11 ARM64 workflow](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48146817218) at [`1780b37`](https://github.com/cocastsu-spec/Dreaming-SLP/commit/1780b3776e21b57779fb07c07e9f30c37af64c54), the pinned official Orca setup ran in a disposable Windows 11 workstation VM. The smoke test checked the installer and both installed executable digests, opened Orca under a clean test profile, and rendered the live **development** plugin panel. It did not unpack the setup and substitute that copy for the installed app. The matching [portable workflow](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48146817412) passed 681 Python + 119 Node checks, with no skips.

The ARM64 result is installation and rendering evidence only. It is not a Windows x64 workstation result, a production plugin installation, physical input, or a native provider turn. No acceptance ID is marked passed by this smoke test.

| Run | Artifact ID | ZIP SHA-256 |
|---|---:|---|
| Windows 11 ARM64 official installer and live panel | `16209915353` | `1760791cdee495a68f90d55c0a15966475cfe3a7d7da85ed738c1c162db3ccd7` |
| Matching portable staging comparison | `16210330296` | `8e9fe387acd3f6f78ec3520ab38eeca99a3ec0acfd3758655ca35dcae76b9905` |

## Task form on the installed ARM64 app

At [`6dbb121`](https://github.com/cocastsu-spec/Dreaming-SLP/commit/6dbb121327afb1244dc247f1575634dd9b7f57ee), the [installed-app task-form job](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48154737993) reopened the sole fixture Run and used scripted controls in the live panel to submit a request. An independent database read confirmed one request for the assigned Lead, including its Vietnamese text and literal file reference. The same inbox read as the wrong role was denied. The test does not open the referenced file, exercise a person's physical input or jump to the Lead's window. It covers part of M02-T01 only.

The separate panel-only job passed on the same commit; [portable checks](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48154738206) passed 687 Python + 119 Node checks (806 total), with no skips. The plugin still ran in development mode; a real provider was not started.

| Check | Artifact ID | ZIP SHA-256 |
|---|---:|---|
| Installed ARM64: scripted Task form and Lead readback | `16212915922` | `773517322ca2625f2a098e8dbd029a2b43c0e4cde5f2190328ee98554db94cf4` |
| Installed ARM64: live panel only | `16211459399` | `199fc4923b584008dd54a098d367d56cc6641b153542179c3c9e034e092b6eab` |
| Matching portable staging comparison | `16213395504` | `0c4cee4741aae8a262c5b91d2a4b313c1d21fa8f3724f40ec86beaafec514fd9` |

## Normal folder plugin on installed Windows 11 ARM64

At [`835a209`](https://github.com/cocastsu-spec/Dreaming-SLP/commit/835a2097e9bd19607f6e1a9e8bdf196cb3aff029), the [folder-plugin job](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48160080321) installed the exact staged Dreaming-SLP folder using Orca's normal local-folder flow. Orca refused both missing and stale approvals before accepting approval for that package. The installed inventory showed a non-development plugin, and its live panel rendered in the clean profile.

The same workflow passed the Task form check separately with the **development** plugin. This does not prove that the normally installed plugin can submit a Task to the Lead. No x64 installation, native provider session, physical input, or full acceptance case was verified. The matching [portable checks](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48160080280) passed 688 Python + 119 Node checks (807 total), no skips.

| Check | Artifact ID | ZIP SHA-256 |
|---|---:|---|
| Installed ARM64: normal folder install and live panel | `16213723245` | `ff6a567a6bc5875b5fd438780c7a174177cf010f6d6366154755b5eb8dedc5cc` |
| Installed ARM64: development plugin Task handoff | `16214814592` | `5e417c1b88c02f5815bfd380321733467573340b2039a20a1176f54667638a2d` |
| Matching portable staging comparison | `16214348482` | `120b4045ca26c8bc5e323c6f611133c5f77eaec45469a5b64bb750835d1aa807` |

The next [normally installed Task trial at `3bc14d0`](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48165751663) installed Orca and created its sole fixture Run from the panel. Orca rejected the first Task form action and readback found no Task request. The probe does not repeat the submission. Orca restores panel state after scripted captures, so a [follow-up](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48168976580) explicitly refreshed the panel in the same capture. Refresh completed but the Task input was still rejected and no request was written. The next probe selects the exact Run by its existing control key after refreshing, rather than assuming refresh selected it. The [explicit selector attempt at `d6b469b`](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48171826516) was rejected before the form was filled; the store remained unchanged. No Task was delivered. Diagnosis of the installed panel selection remains open.

## Normal folder plugin on installed Windows Server 2025 x64

At [`b867862`](https://github.com/cocastsu-spec/Dreaming-SLP/commit/b867862fe082f0578ed1f0aeaea3f524b44d2744), the [Server x64 job](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48174560451) ran the pinned official x64 Orca installer on a disposable Windows Server 2025 VM. It verified the installed executable identities, installed the exact Dreaming-SLP folder, and rendered the live panel. Missing and stale plugin approvals were denied. This is **Windows Server x64**, not a Windows 11 x64 workstation. It did not exercise Task submission, provider operation, or physical input. The same workflow still rejected Run selection in the separate ARM64 normal-plugin Task test; no request was written.

The matching [portable workflow](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48174560455) passed 693 Python + 119 Node checks (812 total), no skips.

| Check | Artifact ID | ZIP SHA-256 |
|---|---:|---|
| Windows Server x64 installer and live normal plugin panel | `16224640682` | `d09dd9156f3400d9c8ff17928ee4193095248aa3215f6eb89a549c6cb7275071` |
| Matching portable staging comparison | `16223849298` | `7ff687900b1af07173cb24caf066bb5416768799f2dc5573ed2d3192119fbd9c` |

At [`5cf0bf9`](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48179730313), ARM64 diagnostics verified the installed plugin's Run index and saved selection, but Orca's scripted test could not find the Run control. No Task was submitted. The next check starts a fresh Desktop process with that same test profile, checks the Run did not change, and drives the reopened form without an in-capture selector. In the same diagnostic run, the separate Server x64 install reached installed-binary verification but timed out waiting for Desktop runtime status. That run does not replace the earlier verified Server panel result.

## Task handoff on the normally installed ARM64 plugin

At [`050bc2b`](https://github.com/cocastsu-spec/Dreaming-SLP/commit/050bc2bb41f7dd873f440889e13e7a71092b0ad3), the [Windows 11 ARM64 job](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48182467195) created one Run with the normal folder-installed plugin and reopened the same disposable profile in a second owned Orca Desktop process. The Run and its stored selection matched before and after reopen. Scripted form controls then produced exactly one request in the assigned Lead's inbox with the original Vietnamese text and literal Windows path. Reading that inbox as the wrong role was denied. No development plugin or RPC was used for this handoff.

This verifies an installed Task handoff to the inbox, not a Lead provider turn or a window jump. Physical input, two-Run routing and Windows 11 x64 remain outside this result. The separate Server x64 installer and normal panel smoke passed on the same commit. The [portable workflow](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48182467192) passed 697 Python + 119 Node checks (816 total), no skips.

| Check | Artifact ID | ZIP SHA-256 |
|---|---:|---|
| Installed ARM64: reopened profile and assigned Lead Task handoff | `16227263390` | `1036886f0d8604f729bd26c069d4c6ef4f3509f38ea2260158e51548f9777ccb` |
| Server x64: installed normal plugin panel | `16227286774` | `9e9e5d4bc1aa22364a586cc0829923636f3bd4345b2bac482c60b92c737aabb4` |
| Matching portable staging comparison | `16227533974` | `911362ebb2b682150145acb4ac12d038d41ce8d419ea9aa9d374536664dc5ae3` |

The [acceptance ledger](acceptance.md) tracks all **89 installed-product criteria** separately. To take the next installed evidence, use an approved clean Windows desktop with an interactive Orca profile, verify the exact staged candidate and plugin registration, and record each user-level case against its acceptance ID. Use an approved test provider identity only for the cases that explicitly need one. Do not publish credentials, raw logs, screenshots from private profiles, or unredacted fixture data. See the [Windows staging and acceptance guide](windows-acceptance.md).

## Two-Run Task routing on the normally installed ARM64 plugin

At [`340f40e`](https://github.com/cocastsu-spec/Dreaming-SLP/commit/340f40ecaf9ceb5e67f241cc46887158bc270359), the [installed ARM64 job](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48187177550) created two distinct fixture Runs in the normal panel. The second Orca Desktop process reopened the same isolated profile and its exact saved selection. One scripted Task was written to Run B's assigned Lead inbox with the original Vietnamese text and path. Run A's durable snapshot remained identical, and the index still contained exactly the two fixture Runs.

The matching [portable workflow](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48187177411) passed 699 Python and 119 Node checks (818 total), with no skips and identical default and Unicode Windows staging results. This is routing and isolation evidence, not concurrent native provider execution, physical input, Lead window jump, or Windows 11 x64 workstation acceptance.

| Check | Artifact ID | ZIP SHA-256 |
|---|---:|---|
| Installed ARM64: reopened profile and isolated two-Run Task handoff | `16230026184` | `521361af2f44df5ba31fe9b9f5c3b10df47c0f802cc92669e190c2506aa48517` |
| Matching portable staging comparison | `16230765439` | `4d1be028bf81db14a66b99871dd4c70143065af2616af8dfa3785aa4fb5c3cd2` |

## Whole-Run Stop on the normally installed ARM64 plugin

At [`49fc026`](https://github.com/cocastsu-spec/Dreaming-SLP/commit/49fc0265341c87c2c382224269a58650e721335e), the [two-Run Stop job](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48190018609/job/147915077740) reopened the saved profile in a fresh Orca Desktop process and drove the normal panel's Stop controls. Cancel left both Runs unchanged. Confirm advanced only Run B's generation and sequence and wrote `STOPPED / NO_NATIVE_LAUNCH`; Run A and the Run index remained unchanged. No running native agent was canceled.

The separate two-Run Task job passed. The single-Run Task job reported a status timeout during Desktop startup before entering the affected phase's panel. Its receipt did not verify a Task handoff at this commit. The [portable workflow](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48190018533) passed 701 Python and 119 Node checks, zero skips, with identical default and Unicode Windows staging results.

| Check | Artifact ID | ZIP SHA-256 |
|---|---:|---|
| Installed ARM64: isolated two-Run Cancel and Confirm Stop | `16230512573` | `3fe4feb13a5581317222c0e8e79acd40f17d07a533327675b25213e752c3465e` |
| Installed ARM64: single-Run Task startup timeout | `16231931777` | `9f16f17eccb745f15d7894075bf9dcc81f8c543468b9b33b409a8a52cb7ed47c` |
| Matching portable staging comparison | `16230433347` | `473249aac69fb5b9a25e36a9e94665b20d6d145233144daddcb4ecc0165a15b3` |

At [`dbd5e4c`](https://github.com/cocastsu-spec/Dreaming-SLP/commit/dbd5e4c3ac850a2e18dab83f6922629b7eed53f5), the [installed matrix](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48192273320) again verified the single-Run Task inbox and two-Run Stop. The isolated two-Run Task case stopped earlier than handoff: Orca's capture reported pending requests while creating the second Run. This was not a Desktop status timeout and did not exercise Task dispatch. The next probe keeps the write count fixed and only observes the panel again without actions before requiring exact durable creation and selection evidence.

| Check | Artifact ID | ZIP SHA-256 |
|---|---:|---|
| Installed ARM64: single-Run Task inbox after startup | `16231418430` | `771a374ffb723278f53e87c07fdf487a6d1f86e7cbff7d824fdb92e56ae008b9` |
| Installed ARM64: two-Run creation still pending at capture | `16232291924` | `eac90fcdc0b61b8a0ee1cc88d7ee13c187c4422ceb81b8875286356f39a6e98f` |

## Windows Server 2025 x64: two-Run Task on the installed plugin

The [pinned Server x64 job](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48194484386/job/147930543539) at [`1db0e57`](https://github.com/cocastsu-spec/Dreaming-SLP/commit/1db0e5762553ab991cae3d60971bdd3d2b79f9a3) verified the normal folder plugin after actual x64 setup. The independent snapshot verified that, after reopening Orca, one Task reached only Run B's assigned Lead with its original Vietnamese text and path. Run A and the index remained intact. This uses scripted controls and no running provider; it remains Server-only evidence, not Windows 11 x64 workstation acceptance. All eight installed workflow jobs passed at this commit, as did 707 Python and 119 Node checks in the [portable workflow](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48194484308).

| Check | Artifact ID | ZIP SHA-256 |
|---|---:|---|
| Installed Server x64: two-Run Task handoff | `16233276586` | `387b5116739e9499f32e55f59cb6a9d8a9642f47560818b6a75ac8d451ef10c4` |
| Matching portable staging comparison | `16232937017` | `bb30cd5841d3452631a2568df7971ea0d36821fb40dbfd0197df895c8d8e04e5` |

## Normal folder plugin on installed Linux x64

At [`95f9673`](https://github.com/cocastsu-spec/Dreaming-SLP/commit/95f9673c5d5d93bbe16f270d540e466e71fe51a7), the [Linux workflow](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48196709090) installed the pinned official Orca `.deb` in a disposable runner. It used a private display, a clean Orca profile and the normal local-folder flow. Missing and stale approvals were denied. The verified Dreaming-SLP folder registered as a normal plugin and its live panel rendered. Task submission, File Changes, provider execution and full Linux or Windows acceptance are outside this particular receipt. The [portable workflow](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48196709128) passed 709 Python and 119 Node checks with zero skips.

| Check | Artifact ID | ZIP SHA-256 |
|---|---:|---|
| Installed Linux x64: normal folder and live panel, inside the Electron receipt bundle | `16233109030` | `0055c8b30d791e99c96a7fbd33e6be985750ed34878ae71b439fa579e3fea173` |
| Matching portable staging comparison | `16233374305` | `5a402e7bc26b3ddff99c6f1b4a6abd14ab5296cfc032b1b1fb1dac7de36bbdcc` |

## File Changes isolation through the Orca worker

At [`46be093`](https://github.com/cocastsu-spec/Dreaming-SLP/commit/46be093c93845779f276ed2da10c33c5aac4e3c3), the [Linux Orca workflow](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48199132131) and [Windows portable Orca workflow](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48199132101) verified two synthetic Runs with distinct worktrees that edit the same tracked path. Run A's commit left Run B's pending edits unchanged, and the base checkout stayed clean. Stale selection and the wrong Run were refused. These use the development plugin IPC, not the installed panel's rendered File Changes list. [Portable checks](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48199132215) passed 710 Python and 119 Node checks, zero skips.

| Check | Artifact ID | ZIP SHA-256 |
|---|---:|---|
| Linux configured File Changes worker | `16235740979` | `fe9ef43cb509bbef665453013bc30107eef553c34d0c9110f642b85d5ad30940` |
| Windows portable configured File Changes worker | `16234993493` | `e7f945bd3c3b706bb29634a748caa1631912ff0ee03853f02e2ffa844e93008a` |
| Matching portable staging comparison | `16234444831` | `189502148533a96ef97b4587429485292050daeceae5e6637bfa637c19eddc7f` |

The first [installed Runbox setup trial](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48202416273) at `326feda` had eight passing installed jobs and one new failure. After the Python worker restart the live capture could not find the Runbox input, so no repository path was submitted or bound by this case. The next trial invokes the panel's ordinary refresh before attempting the dependent input, without repeating a Save action. Its previous sanitized diagnostic is artifact `16237107686` (ZIP SHA-256 `754c058f76f2fa9e2c49c9944bdacc1f29739c9a6abe3610cc99d3aa58f2bd2f`).

In the [second installed Runbox trial](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48203404471) at `2d57e45`, the refresh action succeeded but its next action still could not find the repository input. No Save was reached. The sanitized receipt is artifact `16237507810`, ZIP SHA-256 `0703f1b72982e3708fea49e35448be960c3b5f476a2fb0cf4d533ab7b3f098e4`. This does not identify which runtime or settings condition hid the control. The first-run configuration now reads the declared repository setting independently of Python health; validation and binding are still performed by the worker.

The [third installed Runbox trial](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48205660952) at `c86749f` passed the UI Save, exact on-disk settings readback, restart acknowledgement and passive panel capture, but did not prove the binding directory (receipt `16239270403`, ZIP SHA-256 `24bb1b3b6918a590344ede7f4d5e02c3674f9b1a26b562174a81227c83cf8338`). The next trial requests a read-only refresh after restart before checking the exact binding; it still does not replay Save. The separate Server x64 two-Run Task job did not confirm its neighboring fixture baseline on this run (receipt `16239450997`); that job had passed on the previous candidate, and this result is not counted as a pass.


### Installed Runbox setup on Windows 11 ARM64

At [`aa4f4f4`](https://github.com/cocastsu-spec/Dreaming-SLP/commit/aa4f4f4265ac6891f3159071ba51c389b7061ae7), all nine [installed CI jobs](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48207674701) passed. The ARM64 job installed the pinned Orca release, used the normal folder plugin, saved a synthetic local Git repository through the actual panel, then refreshed after restart to activate the replacement worker. It verified the exact canonical repo-specific Runbox directory, preserved the settings, and left the Git fixture unchanged. It did not open the File Changes list. The Server x64 two-Run Task case also passed on this candidate. The [portable workflow](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48207674646) passed 711 Python and 121 Node tests, with no skips.

| Check | Artifact ID | ZIP SHA-256 |
|---|---:|---|
| Installed Windows 11 ARM64: Runbox bound after restart | `16238329926` | `91e2f47e440966acee9dfe013d1d2054e972532bbc5697acc72eb39e5c0d98ba` |
| Installed Windows Server x64: two-Run Task handoff | `16238679622` | `b5c91eebcb99724998f8f5ee3bce3264b2064b50f5daa5321e62f2a2cd807289` |
| Matching portable staging comparison | `16240065433` | `b8d344248d7637f6e759b4c916a28bf17beb87e723121e5945c31b5d54288438` |

The separate File Changes renderer test uses the official pinned Orca test kit with a mock host. It drives the real panel controls through A → B → A and checks its exact visible Unicode filenames and counts, including removal on a Run switch and independent display after a simulated commit in A. This is a component test, not evidence that an installed Orca displayed File Changes or that a provider was started.

The [first installed File Changes trial](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48211840195) at `dfa1983` reached its first Run-selection capture, but the Run button was disabled immediately after Refresh. No File Changes click or pixel comparison was reached. Receipt `16240992420` (ZIP SHA-256 `db202cb46ba22e42972c1f68c8aa32a135fef35d440d4b0653cb2eccaf4c00ff`) is not a File Changes result. The next trial reopens the exact isolated desktop profile and observes the settled panel before selecting a Run, without issuing Refresh inside the capture. All nine older installed tests passed on the first trial candidate.

The [second installed File Changes trial](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48213831964) at `4523cd1` reached a different second action: it selected A, but the File Changes button was still disabled in the same capture. Receipt `16241258028` (ZIP SHA-256 `a757af7129763b9dbd2828d31b461b474e99a4afe3cc25e3f4c1b4dd30f92a61`) did not reach OCR. The next test limits captures to one scripted action and reads each Run after a fresh owned desktop restores the exact durable selection. All nine other installed jobs passed on the second trial candidate.

The [third installed File Changes trial](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48215840387) at `50ed72a` reached the File Changes action for Run B and the stock OCR process, but did not verify the required rows. Receipt `16243141764` (ZIP SHA-256 `5d184939c062612aa1a4dcf22b9f4ce6702498186ba1204ee81048c122006b6d`) does not establish whether content was clipped, unreadable or not drawn. All nine older installed jobs passed. The panel now shows the scoped result at the top when requested, with its Task and attempt. The next test distinguishes missing heading, counts and rows without exporting capture pixels or text.

At [`5808e76`](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48217696075), the fourth installed File Changes trial could not verify Run B's visible heading. Receipt `16243033836` (ZIP SHA-256 `fd9afb17e1c7d63c86d0619b579ab5fdceebd96ce678cc39cda668be294e8dd1`). The next trial independently calibrates the stock recognizer on a synthetic bitmap and uses a wider light-theme capture of the real panel. It still requires the scope heading, counts and both expected rows. No raw pixels or transcription are included in receipts.

At [`0691de7`](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48219012834) the installed File Changes job stopped with an undifferentiated pixel-stage failure (verified artifact `16244232830`, ZIP SHA-256 `6fd92d01bf037fc966f30484fe39797be8f32edb0ffc59c792a38424156a8ac5`). The calibration now uses a deterministic synthetic PNG without a font dependency on CI, and separates startup or timeout failures of capture and OCR. The actual scope and row assertions are unchanged.
