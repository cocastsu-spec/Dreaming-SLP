# Local webhook ingress boundary

A configured adapter passes the signed event and the selected trigger to the
local Automation API. It can pin the expected owner, Bot, trigger kind and
generation through `OwnedTarget`; this binding is not taken from the event
body. The host injects its credential resolver.

The verifier releases its SQLite snapshot before reading the vault or
checking the signature. At commit it rechecks the store identity and full
trigger policy; a pause or re-enable during lookup invalidates the earlier
verification. Vault failure returns a generic error; no signature, secret,
body, or exception detail is retained. Existing verified-event deduplication
still applies.

`dreaming_slp.webhook_ingress.bind_loopback` supplies a local HTTP adapter
for one explicitly configured trigger, owner, Bot and generation. A
replacement datastore invalidates the old binding even if the trigger
generation is unchanged. It binds
an ephemeral `127.0.0.1` port and does not start itself. A trusted host
supplies the same ingress principal and vault resolver, then owns the
server's lifetime. Only JSON POST to `/v1/dreaming-slp/webhook` is accepted.
The timestamp and HMAC are in `X-Dreaming-Signed-At` and
`X-Dreaming-Signature`; the host rejects browser Origin, ambiguous framing,
and an unbound Host. The reply contains the durable wake reference and status,
not a payload, credential or Run ID. The authorized dispatcher consumes the
pending occurrence separately; receipt intake never launches it.
No public ingress, TLS termination, automatic background server, or live
external webhook is configured by this adapter.

An explicitly authorized host can change an owned webhook to a newly
provisioned vault reference using `rotate_webhook_reference`. The host must
provision different key material; the command does not open either secret.
It requires both Run-independent trigger management and ownership/management
of the destination Bot, plus the exact trigger generation and datastore
instance. Rotating suppresses older queued or claimed deliveries, leaves
already-started Runs alone, and retains their dedup receipts across keys.
Deliveries timestamped before rotation are rejected even when signed with
the replacement key. The rotation record stores only scope, actor, time,
generation and suppression count, not a secret or its reference.
