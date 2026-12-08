# Orca integration evidence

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

The [acceptance ledger](acceptance.md) tracks all **89 installed-product criteria** separately. To take the next installed evidence, use an approved clean Windows desktop with an interactive Orca profile, verify the exact staged candidate and plugin registration, and record each user-level case against its acceptance ID. Use an approved test provider identity only for the cases that explicitly need one. Do not publish credentials, raw logs, screenshots from private profiles, or unredacted fixture data. See the [Windows staging and acceptance guide](windows-acceptance.md).
