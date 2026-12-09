# Account migration and outstanding writes

When a Peer on a Run has an MCP write in flight, cancel pending, or uncertain,
lease-backed account switching waits for that write to be resolved. The
broker checks when reserving an account; the migration controller checks
again when beginning and accepting native readback. A write already queued
for a Peer stays queued while its leased migration is pending or unresolved.
An affected call's status can include a migration hold reason. The hold is
not a denial, a cancellation receipt, or permission to replay the effect.
MCP records identify the Run and actor rather than a reliable Task, so the
hold is conservative for that actor within the Run only.

A local fixture verifies that a real stdio server can write once and lose its
reply, that independent readback is required to reconcile, that a neighboring
actor's write can continue, and that the affected write is not replayed
when migration reopens dispatch. Provider identity and migration readback in
this fixture are simulated, not a live account switch or Orca certification.

Run goal status exposes only aggregate MCP write counts for the selected
Run. An in-flight write differs from an uncertain or cancel-pending write;
no server, actor, effect ID, arguments or tool result is shown. Even when
independent verification passed, CompleteRun cannot close the Run while
such a write remains unsettled. The completion check shares its SQLite
transaction with Run state, and a closed Run cannot claim queued sends.

A Task can still receive a handback and a Reviewer verdict during a native
move. Its Lead cannot finalize acceptance while an account move backed by a
lease is pending or fenced. This preserves the Task's review state so the
trusted adapter can still reconcile the move. Run completion also checks
that no such move is unsettled, including after reopening older data with
an already accepted Task. Goal status can say it is waiting for the account
move without exposing the account, lease, or migration identifiers. Neither
gate changes Stop behavior or claims native continuity from a logical move.

A separate simulated quota regression keeps the Run waiting when the only
account with capacity is excluded. Once fresh quota makes two eligible
choices available, it reserves the configured priority account. A duplicate
reservation and migration request reuse the same result, and the committed
fixture keeps the original provider thread. This exercises persisted policy
and migration boundaries, not an automatic native wake or a real login.
