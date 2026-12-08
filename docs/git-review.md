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
