# Dependency boundaries

The product checkout does not vendor stores, account credentials, browser profiles, transcripts, or upstream application binaries. Source and generated staging trees are separate.

| Integration | What is in this checkout | Host requirement and proof |
|---|---|---|
| Orca | Original component panel, worker and explicit staged manifest | Obtain approved installation in a clean profile; an official CLI component preview validates rendering only. |
| Paseo | Original adapter using documented local CLI and optional public SDK | Trusted host configures a loopback daemon and explicit provider/mode allowlist. A Paseo agent ID is never treated as a provider thread ID. |
| Cockpit Tools | Original, read-only quota mapping based on public protocol documentation | Compatible separately installed Cockpit CLI/app and account observation. This checkout neither redistributes Cockpit code nor changes the OS default account. |

The Cockpit adapter reads cached quota only. Use an exact configured account ID, as in the [upstream CLI documentation](https://github.com/jlcodes99/cockpit-tools/blob/main/README.en.md#cockpit-cli). If the output does not attest that ID, the adapter reports a mismatch and ignores any numbers. The host must independently supply the provider observation timestamp; reading a cache never advances it. Hourly and weekly windows stay distinct and a reset time only signals when to refresh.

For the local Orca panel, a trusted host may persist a `QuotaReceipt` via `QuotaCache.record` under `quota.write@quota/human`. Supply a non-sensitive, stable display alias for each account; no raw account ID, token, or path is stored. The panel reads only its own cached summary through `quota.read@quota/human`. This is not a vendor refresh, account-selection policy, or migration action. Older responses cannot overwrite newer observations; a failed live read never makes an older value look current.
| T3 Code | Local host/pair/route authority model and a read-only parser for a documented T3 local CLI export | A separately authenticated host adapter must prove its real route, same target and native Stop. No T3 command, pairing or control is invoked by the parser. |
| ACP / MCP | Original bounded local stdio adapters | Approved executables with a separately enforced host sandbox. A protocol adapter is not a process sandbox. |
| Playwright | Optional host adapter | Approved Playwright runtime and sandbox-capable Chromium; no private credentials inherited from public artifacts. |
| Legacy SLP 1.3.0 | Design and runtime comparison baseline only | Keep ownership, profile scopes, and private data separate. No legacy archive is part of the public source. |

A maintainer should record exact upstream release, declared license, immutable artifact digest, and the verified fixture/live boundary for any vendor binary later added to a distribution. No license change for this checkout is implied by using a documented external protocol.
Provider account reservations are local SQLite leases, not proof of login or quota. Release requires the receipt for that particular acquisition and the same holder, Run and native binding. An older receipt cannot release a replacement lease even when it is reacquired by the same holder. Legacy rows without receipts remain exclusive until their original expiration.

Use the reserved migration path when integrating a provider: begin with the exact target receipt and recheck it when attesting completion. The lease uses the Kernel Run generation, which is distinct from the provider session epoch. A lease that expired or was replaced after beginning cannot authorize the old move. The unreserved path still supports existing simulations and is not live-provider acceptance.
