from dataclasses import asdict, replace
import json
import unittest

from dreaming_slp.remote import Target
from dreaming_slp.store import Principal, Rejected
from dreaming_slp.t3_transport import (MAX_THREAD_LIST_BYTES, SOURCE_REVISION, LocalSource,
                                      NativeReadback, PinnedT3Session, inspect_local_receipts)


def packet(data):
    return json.dumps(data).encode("utf-8")


class T3TransportTests(unittest.TestCase):
    def setUp(self):
        self.owner = Principal("machineOwner", frozenset({"remote.inspect-t3@host/host1"}))
        self.target = Target("slpRun", "peer", "launch", 4, "nativeThread1")
        self.pin = PinnedT3Session("host1", "a" * 64, "approvedProfile", "project1", "t3Thread1", self.target)
        self.origin = LocalSource("host1", "a" * 64, "approvedProfile", "machineOwner",
                                  SOURCE_REVISION, "synthetic_fixture")
        self.setup = {
            "service": {"supported": True, "installed": True, "installedVersion": "0.1.13", "otherBaseDir": None},
            "connect": {"enabled": False, "revoked": True},
            "lan": {"enabled": True, "inheritedDefault": False, "hostOverride": "privacy-sensitive.address"},
        }
        self.listed = [{"threadId": "t3Thread1", "projectId": "project1", "status": "running",
                        "itemCount": 93, "latestRunId": "vendorRun", "title": "synthetic-private-title",
                        "link": "https://example.invalid/?token=" + "EXAMPLE_FIXTURE_SECRET"}]

    def inspect(self, *, owner=None, origin=None, setup=None, threads=None, native=None):
        return inspect_local_receipts(owner or self.owner, self.pin, origin or self.origin,
                                      setup_json=packet(self.setup) if setup is None else setup,
                                      thread_list_json=packet(self.listed) if threads is None else threads,
                                      native=native)

    def test_status_is_configuration_only_and_sanitized(self):
        receipt = self.inspect()
        self.assertEqual((receipt.service, receipt.connect_config, receipt.thread_status),
                         ("configured", "revoked", "running"))
        self.assertTrue(receipt.lan_configured)
        self.assertEqual((receipt.route_health, receipt.product_gate, receipt.native_binding),
                         ("not_tested", "NOT_RUN", "not_proven"))
        self.assertFalse(receipt.public_route_changes)
        self.assertIsNone(receipt.orca_cursor)
        public = packet(asdict(receipt))
        for private in (b"privacy-sensitive.address", b"synthetic-private-title", b"EXAMPLE_FIXTURE_SECRET",
                        b"project1", b"t3Thread1", b"host1", b"nativeThread1"):
            self.assertNotIn(private, public)

    def test_exact_local_readback_keeps_cursors_and_continuity_distinct(self):
        native = NativeReadback(self.origin, self.target, 12)
        receipt = self.inspect(native=native)
        self.assertEqual((receipt.orca_cursor, receipt.t3_item_count), (12, 93))
        self.assertEqual((receipt.native_binding, receipt.product_gate), ("independent_exact_readback", "NOT_RUN"))
        for altered in (
            replace(self.target, thread="forked"),
            replace(self.target, peer="different"),
            replace(self.target, run="different"),
            replace(self.target, generation=3),
            replace(self.target, launch="replacement"),
        ):
            with self.assertRaisesRegex(Rejected, "NATIVE_BINDING_MISMATCH"):
                self.inspect(native=replace(native, target=altered))
        with self.assertRaisesRegex(Rejected, "NATIVE_BINDING_MISMATCH"):
            self.inspect(native=replace(native, source=replace(self.origin, profile="wrong")))

    def test_identity_scope_local_profile_and_source_pin(self):
        with self.assertRaisesRegex(Rejected, "SCOPE_DENIED"):
            self.inspect(owner=replace(self.owner, grants=frozenset()))
        with self.assertRaisesRegex(Rejected, "SCOPE_DENIED"):
            self.inspect(origin=replace(self.origin, acquired_by="someoneElse"))
        for value in (replace(self.origin, host="lookalike"), replace(self.origin, fingerprint="b" * 64),
                      replace(self.origin, profile="default")):
            with self.assertRaisesRegex(Rejected, "T3_LOCAL_SOURCE_MISMATCH"):
                self.inspect(origin=value)
        with self.assertRaisesRegex(Rejected, "T3_NOT_LOCAL"):
            self.inspect(origin=replace(self.origin, evidence_kind="remote_untrusted"))
        with self.assertRaisesRegex(Rejected, "UNSUPPORTED_T3_REVISION"):
            self.inspect(origin=replace(self.origin, source_revision="b" * 40))
        other = {**self.setup, "service": {**self.setup["service"], "otherBaseDir": "/private/other/profile"}}
        with self.assertRaisesRegex(Rejected, "^T3_PROFILE_MISMATCH$"):
            self.inspect(setup=packet(other))

    def test_rejects_t3_session_lookalike_and_linked_environment(self):
        with self.assertRaisesRegex(Rejected, "T3_PROJECT_MISMATCH"):
            self.inspect(threads=packet([{**self.listed[0], "projectId": "otherProject"}]))
        with self.assertRaisesRegex(Rejected, "T3_THREAD_MISMATCH"):
            self.inspect(threads=packet([{**self.listed[0], "threadId": "replacement"}]))
        with self.assertRaisesRegex(Rejected, "T3_NOT_LOCAL"):
            self.inspect(threads=packet([{**self.listed[0], "delegatedFrom": {"remoteProject": "ignored"}}]))
        with self.assertRaisesRegex(Rejected, "INVALID_T3_RECEIPT"):
            self.inspect(threads=packet(self.listed * 2))

    def test_refuses_ambiguous_oversize_or_undocumented_vendor_protocol(self):
        for unsupported in (b'{"service":{},"service":{}}', b'{"service":NaN}', b'\xff', b'{garbage'):
            with self.subTest(unsupported=unsupported), self.assertRaisesRegex(Rejected, "^INVALID_T3_RECEIPT$"):
                self.inspect(setup=unsupported)
        with self.assertRaisesRegex(Rejected, "INVALID_T3_RECEIPT"):
            self.inspect(threads=b" " * (MAX_THREAD_LIST_BYTES + 1))
        with self.assertRaisesRegex(Rejected, "UNSUPPORTED_T3_RECEIPT"):
            self.inspect(threads=packet([{**self.listed[0], "status": "unknown-to-version"}]))
        with self.assertRaisesRegex(Rejected, "UNSUPPORTED_T3_RECEIPT"):
            self.inspect(setup=packet({**self.setup, "new_field": True}))
