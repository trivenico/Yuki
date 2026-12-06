import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from automation.provider_rate_limit_ledger import ProviderRateLimitLedger


class ProviderRateLimitLedgerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.now = [1000.0]
        self.path = str(Path(self.temp.name) / "shared.db")
        self.policy = {"provider": (2, 0.5)}
        self.ledger = ProviderRateLimitLedger(
            self.path, policies=self.policy, clock=lambda: self.now[0],
        )

    def test_capacity_is_shared_across_ledger_instances(self):
        second = ProviderRateLimitLedger(
            self.path, policies=self.policy, clock=lambda: self.now[0],
        )
        self.assertTrue(self.ledger.acquire("provider").allowed)
        self.assertTrue(second.acquire("provider").allowed)
        denied = self.ledger.acquire("provider")
        self.assertFalse(denied.allowed)
        self.assertEqual(denied.retry_after_seconds, 2.0)

    def test_refill_restores_capacity(self):
        self.ledger.acquire("provider")
        self.ledger.acquire("provider")
        self.assertFalse(self.ledger.acquire("provider").allowed)
        self.now[0] += 2
        self.assertTrue(self.ledger.acquire("provider").allowed)

    def test_clock_rollback_does_not_mint_quota(self):
        self.ledger.acquire("provider")
        self.ledger.acquire("provider")
        self.now[0] += 1
        self.assertFalse(self.ledger.acquire("provider").allowed)
        self.now[0] -= 100
        self.assertFalse(self.ledger.acquire("provider").allowed)

    def test_concurrent_workers_cannot_exceed_capacity(self):
        ledgers = [
            ProviderRateLimitLedger(self.path, policies=self.policy, clock=lambda: self.now[0])
            for _ in range(8)
        ]
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda ledger: ledger.acquire("provider").allowed, ledgers))
        self.assertEqual(sum(results), 2)

    def test_snapshot_is_non_consuming_and_reports_refill(self):
        before = self.ledger.snapshot("provider")
        self.assertEqual(before["available_tokens"], 2.0)
        self.assertTrue(self.ledger.acquire("provider").allowed)
        after = self.ledger.snapshot("provider")
        self.assertEqual(after["available_tokens"], 1.0)
        self.assertEqual(after["retry_after_seconds"], 0.0)
        self.now[0] += 2
        self.assertEqual(self.ledger.snapshot("provider")["available_tokens"], 2.0)

    def test_unknown_provider_and_invalid_policy_fail_closed(self):
        with self.assertRaises(ValueError):
            self.ledger.acquire("unconfigured")
        with self.assertRaises(ValueError):
            ProviderRateLimitLedger(
                str(Path(self.temp.name) / "bad.db"),
                policies={"provider": (0, 1)},
                clock=lambda: self.now[0],
            )


if __name__ == "__main__":
    unittest.main()
