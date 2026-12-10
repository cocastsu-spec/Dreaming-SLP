# Git-backed task review

For a task whose review target is a Git commit, the trusted local host submits
the full SHA-1 or SHA-256 Git object ID as `gitCommit` on `Handback`. The
`digest` is the output of `git_review_digest(gitCommit)` and scopes the same
attempt's Review and AcceptTask. It identifies a pinned Git commit, not a
branch name or a SHA-256 digest of the checkout bytes. Later attempts of a
Git-backed task must also hand back a Git commit. Generic artifact-based
handbacks with no Git target still use the existing artifact flow.

A host with an explicitly supplied Runbox can call `AcceptGitTask` through the
in-process bridge using both `AcceptTask` and `GitReviewHead` authority for the
Run. The actor must be the assigned Lead; the request supplies the selected
store identity, expected Run sequence and generation, task, attempt, digest,
and idempotency key. The host, not the request, selects the Runbox. The
bridge rechecks the registered worktree, refuses a changed HEAD or ordinary
pending changes, and then commits the immutable decision with a Run state
compare-and-swap. Git observation is not a checkout lock: a later edit does
not change which commit was accepted. No live review role, account, Git
path, or new Orca permission is enabled by default.

The Linux fixture uses real Git worktrees and SQLite and verifies Stop, replay,
stale commits, generic downgrade, and scope denials. It is not live
provider-session or installed Orca acceptance.

A trusted local launcher can also opt in over stdio. In addition to the
existing absolute data directory, it must set the exact `--git-review-run`
and existing `--runbox-repo` / `--runbox-root` pair, and pass the assigned
Lead's `AcceptTask` and `GitReviewHead` grants for that Run. Request JSON
cannot select another Run, change the configured roots, or add grants.
Omitting the opt-in leaves Git acceptance unavailable; it is not enabled by
the standard Orca worker. A missing data store is not initialized.

After a required revision, a passing Git review must map each prior finding
ID to an evidence reference submitted with the current handback, using
`closures` (for example, `{"F1":"blank-input-regression"}`). Only the assigned
Reviewer records this decision. A reference listed only on a prior attempt, an omitted finding, or an
unrecognized finding cannot satisfy the rule. Later revision
requests carry forward all prior findings until a candidate passes with all
closures. The reference is a reviewer attestation to the test or artifact;
the Kernel does not treat a string label as proof that a test was run.

The separate Codex loopback fixture connects the same-Peer cold-resume path to
real Git handbacks. Its harness writes two synthetic candidate commits in one
worktree; a separate Git read checks the old and corrected inputs. It checks
that stale review, stale closure evidence, Peer self-acceptance, and moved HEAD
cannot accept a candidate, then rechecks the exact corrected commit before
the assigned Lead accepts it. The independent Run verification still follows
Task acceptance. The local model does not write the commit, and the fixture
does not verify a real provider account, installed Orca UI, or E02 acceptance.

Orca's owner-only attempt history shows the Git object ID separately from the
SHA-256 review digest when the historical handback and durable receipts match.
This is a read of the specific attempt, not a fresh observation of HEAD. Older
or inconsistent records are not promoted to a verified Git pin, and the generic
reader does not receive the commit ID.
