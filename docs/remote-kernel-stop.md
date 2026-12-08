# Remote Stop handoff

A trusted bridge can publish a remote target from a registered native
assignment using `target_for_native`. The opaque launch anchor includes
the full assignment and attempt. A paired device queues Stop for that
publication; reconnecting over a different approved route does not create
a second Stop for the same operation ID.

The local host resolves the exact current native registry target and supplies
its authorized Run Lead or owner separately. `enqueue_kernel_stop` verifies
the device pairing, target and attempt again, then records Kernel StopPeer
and the remote correlation in one SQLite transaction. Native-anchored
requests cannot use the legacy fixture-only Stop path. `kernel_queued`
means only that the Kernel recorded the request, not that a provider,
terminal or process actually stopped.

The test exercises the local Kernel handoff and simulated route changes.
A mobile route, native transport and installed Orca are not exercised here.

For native-anchored requests only the registered local dispatcher can claim
the linked effect. It checks the original target anchor before sending,
then requires exact quiescence readback. The Kernel confirmation and
remote acknowledgment are committed atomically. After a missing or
wrong-target reply, the device sees `uncertain`; replay reads the existing
state and cannot send again. A neighboring Peer is not a substitute.
