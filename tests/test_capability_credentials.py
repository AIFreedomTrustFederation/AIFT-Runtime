"""Offline capability credential contract tests; no real credentials."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime" / "bootstrap"))
from aetherion_bootstrap import capabilities as cap


class CapabilityTests(unittest.TestCase):
    def setUp(self):
        self.now = 100
        self.grant = cap.Grant("agent:engineer", "aift-os", "read", "repo:example")
        self.broker = cap.CapabilityBroker([self.grant], clock=lambda: self.now)

    def test_exact_scope_and_default_deny(self):
        token = self.broker.issue(self.grant)
        self.assertTrue(self.broker.authorize(token, self.grant))
        for other in (
            cap.Grant("agent:other", "aift-os", "read", "repo:example"),
            cap.Grant("agent:engineer", "vps", "read", "repo:example"),
            cap.Grant("agent:engineer", "aift-os", "write", "repo:example"),
            cap.Grant("agent:engineer", "aift-os", "read", "repo:other"),
        ):
            self.assertFalse(self.broker.authorize(token, other))
            with self.assertRaises(PermissionError):
                self.broker.issue(other)
        with self.assertRaises(PermissionError):
            cap.CapabilityBroker().issue(self.grant)

    def test_expiry_and_restart(self):
        token = self.broker.issue(self.grant, ttl_seconds=10)
        self.now = 109
        self.assertTrue(self.broker.authorize(token, self.grant))
        self.assertFalse(cap.CapabilityBroker([self.grant]).authorize(token, self.grant))
        self.now = 110
        self.assertFalse(self.broker.authorize(token, self.grant))

    def test_unique_hash_only_and_revoke(self):
        first = self.broker.issue(self.grant)
        second = self.broker.issue(self.grant)
        self.assertNotEqual(first, second)
        self.assertNotIn(first, repr(self.broker._leases))
        self.assertEqual(len(self.broker._leases), 2)
        self.assertTrue(self.broker.revoke(first))
        self.assertFalse(self.broker.authorize(first, self.grant))
        self.assertTrue(self.broker.authorize(second, self.grant))
        self.assertEqual(self.broker.revoke_grant(self.grant), 1)
        self.assertFalse(self.broker.authorize(second, self.grant))
        with self.assertRaises(PermissionError):
            self.broker.issue(self.grant)

    def test_invalid_inputs_and_capacity(self):
        for ttl in (0, -1, 901, True, 1.5):
            with self.assertRaises(ValueError):
                self.broker.issue(self.grant, ttl_seconds=ttl)
        for token in ("", "bad", "a" * 44, None):
            self.assertFalse(self.broker.authorize(token, self.grant))
        with self.assertRaises(ValueError):
            cap.Grant("agent:*", "aift-os", "read", "repo:example")
        with patch.object(cap, "MAX_ACTIVE", 1):
            self.broker.issue(self.grant, ttl_seconds=1)
            with self.assertRaises(RuntimeError):
                self.broker.issue(self.grant)
            self.now += 1
            self.assertTrue(self.broker.authorize(self.broker.issue(self.grant), self.grant))
