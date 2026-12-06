import unittest
from types import SimpleNamespace

from automation.recurring_execution_policy import (
    RecurringExecutionDecision,
    RecurringExecutionPolicy,
    RecurringTaskPolicy,
)


class RecurringExecutionPolicyTests(unittest.TestCase):
    def setUp(self):
        self.actor = SimpleNamespace(user_id="owner")
        self.occurrence = SimpleNamespace(task_type="research.brief", occurrence_id="occ-1")
        self.calls = []
        self.policy = RecurringExecutionPolicy(
            task_policy=lambda task: RecurringTaskPolicy(
                "read_only", frozenset({"research:read"}), "v1",
            ),
            consent_check=lambda *args: self.calls.append("consent") or True,
            approval_check=lambda *args: self.calls.append("approval") or True,
            reserve_budget=lambda *args: self.calls.append("budget") or True,
        )

    def evaluate(self):
        return self.policy.evaluate(
            actor=self.actor, workspace_id="ws-" + "a" * 24,
            occurrence=self.occurrence,
        )

    def test_read_only_requires_consent_and_budget_but_not_approval(self):
        result = self.evaluate()
        self.assertTrue(result.allowed)
        self.assertEqual(self.calls, ["consent", "budget"])

    def test_external_write_requires_fresh_approval(self):
        self.policy = RecurringExecutionPolicy(
            task_policy=lambda _: RecurringTaskPolicy(
                "external_write", frozenset({"mail:send"}), "v2",
            ),
            consent_check=lambda *args: True,
            approval_check=lambda *args: self.calls.append("approval") or True,
            reserve_budget=lambda *args: True,
        )
        self.assertTrue(self.evaluate().allowed)
        self.assertEqual(self.calls, ["approval"])

    def test_revoked_consent_denies_before_approval_or_budget(self):
        self.policy = RecurringExecutionPolicy(
            task_policy=lambda _: RecurringTaskPolicy(
                "high_impact", frozenset({"workspace:delete"}), "v3",
            ),
            consent_check=lambda *args: False,
            approval_check=lambda *args: self.calls.append("approval") or True,
            reserve_budget=lambda *args: self.calls.append("budget") or True,
        )
        result = self.evaluate()
        self.assertFalse(result.allowed)
        self.assertEqual(result.reason_code, "consent_missing_or_revoked")
        self.assertEqual(self.calls, [])

    def test_high_impact_requires_fresh_approval(self):
        self.policy = RecurringExecutionPolicy(
            task_policy=lambda _: RecurringTaskPolicy(
                "high_impact", frozenset({"deploy:production"}), "v4",
            ),
            consent_check=lambda *args: True,
            approval_check=lambda *args: False,
            reserve_budget=lambda *args: self.calls.append("budget") or True,
        )
        result = self.evaluate()
        self.assertFalse(result.allowed)
        self.assertEqual(result.reason_code, "fresh_approval_required")
        self.assertEqual(self.calls, [])

    def test_budget_exhaustion_denies_and_callback_error_fails_closed(self):
        self.policy = RecurringExecutionPolicy(
            task_policy=lambda _: RecurringTaskPolicy(
                "read_only", frozenset(), "v1",
            ),
            consent_check=lambda *args: True,
            approval_check=lambda *args: True,
            reserve_budget=lambda *args: False,
        )
        self.assertEqual(self.evaluate().reason_code, "workspace_budget_exhausted")
        self.policy = RecurringExecutionPolicy(
            task_policy=lambda _: (_ for _ in ()).throw(RuntimeError("secret")),
            consent_check=lambda *args: True,
            approval_check=lambda *args: True,
            reserve_budget=lambda *args: True,
        )
        self.assertEqual(self.evaluate().reason_code, "policy_unavailable")


if __name__ == "__main__":
    unittest.main()
