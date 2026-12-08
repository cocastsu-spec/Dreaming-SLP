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
