# Orca integration evidence

Verified checkpoint: [`adc86aa64151081f9e5c987d496c7c3b2b688b40`](https://github.com/cocastsu-spec/Dreaming-SLP/commit/adc86aa64151081f9e5c987d496c7c3b2b688b40), on `dots/cross-platform`. Orca version: **1.4.290**.

**Not an installation sign-off.** Linux CI installed the pinned Orca package on a disposable runner. Windows Server CI ran Orca from the pinned setup payload **without installing it**. Dev plugins used fresh test profiles and synthetic repositories, tasks, and peers. No production profile, provider login, provider turn, or provider cancellation was tested.

| Check | What was verified | What remains unverified |
|---|---|---|
| Portable suite | 675 Python + 119 Node = **794 checks**, no skips. Windows normal staging and staging from a path containing spaces and Unicode produced the same package and counts. | A Windows installer or production profile. |
| Panel display | The live panel rendered and settled in the Orca desktop app on Linux and in unpacked Orca on Windows Server CI. | Human clicks, keyboard input, and registration in a clean end-user Windows installation. |
| Task handoff | A configured worker created and read back a Run, then passed one idempotent request to the assigned Lead's inbox. Reading the Lead inbox as the wrong role was denied; the fixture path round-tripped without being opened. | A native provider receiving or acting on the task. |
| File Changes | Two Runs used the same repository and task ID but different worktrees. A read of A, B, then A stayed scoped. A commit in A did not change B; stale or unknown selections were denied. | The same interaction via a user's installed Windows panel. |
| Stop Peer | A launch that had not been sent was blocked for the selected Peer only. After a synthetic launch was claimed but delivery was unknown, Stop stayed pending, a late confirmation was rejected, and replay did not change either neighboring Peer or stop the Run. | Stopping a native provider process that is actually running. |

## Exact receipts

Each linked run is for the checkpoint above. Artifacts are GitHub Actions ZIPs and may expire. The hashes identify those ZIPs, not an installer or a signing certificate.

| Run | Artifact ID | ZIP SHA-256 |
|---|---:|---|
| [Portable checks and Windows staging comparison](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48128360711) | `16199606208` | `d7bf80b38d1da8747e0be3c731f0c08e727de354c165be953f88d2bf37ee67d9` |
| [Linux Orca worker and live panel](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48128360257) | `16197909672` | `a00f36f0a636becf8c8fb8278428be8ab9a8dfe13e4ce990bfef0e5922d1f104` |
| [Windows Server portable Orca worker and live panel](https://github.com/cocastsu-spec/Dreaming-SLP/actions/runs/48128360201) | `16199905117` | `eaec3f9cbbb8de3e1509a90073437c7df2a9eba2ec5f77658800912d81087ea3` |

The prior [`8eed6fa` checkpoint](https://github.com/cocastsu-spec/Dreaming-SLP/commit/8eed6fa1ec3bc4ab53b829ef54130e9806b0b3a6) passed the portable suite but failed the real Orca replay on both operating systems: an already-pending Stop returned a non-JSON proof value. The correction omits proof until it exists. The new regression distinguishes pending from verified stop without promoting a provider cancellation.

The [acceptance ledger](acceptance.md) tracks all **89 installed-product criteria** separately. To take the next installed evidence, use an approved clean Windows desktop with an interactive Orca profile, verify the exact staged candidate and plugin registration, and record each user-level case against its acceptance ID. Use an approved test provider identity only for the cases that explicitly need one. Do not publish credentials, raw logs, screenshots from private profiles, or unredacted fixture data. See the [Windows staging and acceptance guide](windows-acceptance.md).
