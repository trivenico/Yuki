import unittest
from unittest.mock import Mock

from core.account_erasure_coordinator import AccountErasureCoordinator
from core.account_erasure_ledger import ERASURE_STAGES
from core.account_erasure_worker import AccountErasureWorker


class FakeCoordinator(AccountErasureCoordinator):
    def __init__(self, ledger):
        self.ledger = ledger
        self.run_session_revocation_stage = Mock(return_value={
            "stage_name": ERASURE_STAGES[0], "status": "completed",
        })
        self.run_active_work_fence_stage = Mock(return_value={
            "stage_name": ERASURE_STAGES[1], "status": "completed",
        })
        self.run_conversations_stage = Mock(return_value={
            "stage_name": ERASURE_STAGES[2], "status": "completed",
        })


class AccountErasureWorkerTests(unittest.TestCase):
    def setUp(self):
        self.ledger = Mock()
        self.coordinator = FakeCoordinator(self.ledger)
        self.worker = AccountErasureWorker(self.coordinator)

    @staticmethod
    def _request(statuses=None):
        statuses = statuses or {}
        return {"stages": [
            {"stage_name": name, "status": statuses.get(name, "pending"),
             "reason_code": "operator_review"}
            for name in ERASURE_STAGES
        ]}

    def test_dispatches_only_first_eligible_stage_once(self):
        self.ledger.get_request.return_value = self._request()

        result = self.worker.run_once(owner_id="owner-1", request_id="request-1")

        self.assertTrue(result["dispatched"])
        self.coordinator.run_session_revocation_stage.assert_called_once_with(
            owner_id="owner-1", request_id="request-1",
        )
        self.coordinator.run_active_work_fence_stage.assert_not_called()

    def test_retries_first_failed_stage_without_skipping(self):
        self.ledger.get_request.return_value = self._request({
            ERASURE_STAGES[0]: "completed", ERASURE_STAGES[1]: "failed",
        })

        result = self.worker.run_once(owner_id="owner-1", request_id="request-1")

        self.assertTrue(result["dispatched"])
        self.coordinator.run_active_work_fence_stage.assert_called_once_with(
            owner_id="owner-1", request_id="request-1",
        )
        self.coordinator.run_conversations_stage.assert_not_called()

    def test_failed_stage_at_attempt_budget_is_not_dispatched_again(self):
        request = self._request({
            ERASURE_STAGES[0]: "completed", ERASURE_STAGES[1]: "failed",
        })
        request["stages"][1]["attempts"] = 3
        self.ledger.get_request.return_value = request

        result = self.worker.run_once(owner_id="owner-1", request_id="request-1")

        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["reason_code"], "retry_budget_exhausted")
        self.assertEqual(result["attempts"], 3)
        self.assertFalse(result["dispatched"])
        self.coordinator.run_active_work_fence_stage.assert_not_called()

    def test_rejects_invalid_stage_attempt_count(self):
        request = self._request({ERASURE_STAGES[0]: "completed"})
        request["stages"][1]["attempts"] = True
        self.ledger.get_request.return_value = request

        with self.assertRaisesRegex(RuntimeError, "erasure_stage_attempt_count_invalid"):
            self.worker.run_once(owner_id="owner-1", request_id="request-1")

    def test_never_skips_blocked_stage(self):
        self.ledger.get_request.return_value = self._request({
            ERASURE_STAGES[0]: "completed", ERASURE_STAGES[1]: "blocked",
        })

        result = self.worker.run_once(owner_id="owner-1", request_id="request-1")

        self.assertEqual(result["status"], "blocked")
        self.assertFalse(result["dispatched"])
        self.coordinator.run_conversations_stage.assert_not_called()

    def test_does_not_steal_running_stage_lease(self):
        self.ledger.get_request.return_value = self._request({
            ERASURE_STAGES[0]: "completed", ERASURE_STAGES[1]: "running",
        })

        result = self.worker.run_once(owner_id="owner-1", request_id="request-1")

        self.assertEqual(result["status"], "awaiting_worker_recovery")
        self.assertFalse(result["dispatched"])
        self.coordinator.run_active_work_fence_stage.assert_not_called()

    def test_reclaimed_running_stage_reports_second_fence_requirement(self):
        request = self._request({
            ERASURE_STAGES[0]: "completed", ERASURE_STAGES[1]: "running",
        })
        request["stages"][1]["lease_fence_evidence_ref"] = "supervisor-proof:old-worker"
        self.ledger.get_request.return_value = request

        result = self.worker.run_once(owner_id="owner-1", request_id="request-1")

        self.assertEqual(result["status"], "awaiting_reclaimed_worker_fence")
        self.assertTrue(result["original_worker_fenced"])
        self.assertFalse(result["dispatched"])
        self.coordinator.run_active_work_fence_stage.assert_not_called()

    def test_unreclaimed_running_stage_reports_initial_worker_recovery(self):
        self.ledger.get_request.return_value = self._request({
            ERASURE_STAGES[0]: "completed", ERASURE_STAGES[1]: "running",
        })

        result = self.worker.run_once(owner_id="owner-1", request_id="request-1")

        self.assertEqual(result["status"], "awaiting_worker_recovery")
        self.assertFalse(result["original_worker_fenced"])
        self.assertFalse(result["dispatched"])

    def test_returns_completed_only_when_every_stage_is_completed(self):
        self.ledger.get_request.return_value = self._request({
            name: "completed" for name in ERASURE_STAGES
        })

        result = self.worker.run_once(owner_id="owner-1", request_id="request-1")

        self.assertEqual(result["status"], "completed")
        self.assertFalse(result["dispatched"])
        self.coordinator.run_session_revocation_stage.assert_not_called()

    def test_rejects_malformed_ledger_request_record(self):
        self.ledger.get_request.return_value = None

        with self.assertRaisesRegex(RuntimeError, "erasure_request_invalid"):
            self.worker.run_once(owner_id="owner-1", request_id="request-1")

    def test_rejects_incomplete_or_duplicate_stage_inventory(self):
        incomplete = {"stages": []}
        duplicate = self._request()
        duplicate["stages"][-1] = dict(duplicate["stages"][0])
        for request in (incomplete, duplicate):
            with self.subTest(request=request):
                self.ledger.get_request.return_value = request
                with self.assertRaisesRegex(RuntimeError, "erasure_stage_inventory_invalid"):
                    self.worker.run_once(owner_id="owner-1", request_id="request-1")

    def test_rejects_unknown_stage_status(self):
        self.ledger.get_request.return_value = self._request({
            ERASURE_STAGES[0]: "unknown",
        })

        with self.assertRaisesRegex(RuntimeError, "erasure_stage_status_invalid"):
            self.worker.run_once(owner_id="owner-1", request_id="request-1")

    def test_rejects_missing_stage_adapter(self):
        self.ledger.get_request.return_value = self._request({
            ERASURE_STAGES[0]: "completed", ERASURE_STAGES[1]: "pending",
        })
        self.coordinator.run_active_work_fence_stage = None

        with self.assertRaisesRegex(RuntimeError, "erasure_stage_adapter_unavailable"):
            self.worker.run_once(owner_id="owner-1", request_id="request-1")

    def test_rejects_mismatched_coordinator_result(self):
        self.ledger.get_request.return_value = self._request()
        self.coordinator.run_session_revocation_stage.return_value = {
            "stage_name": ERASURE_STAGES[1], "status": "completed",
        }

        with self.assertRaisesRegex(RuntimeError, "erasure_stage_result_invalid"):
            self.worker.run_once(owner_id="owner-1", request_id="request-1")

    def test_stage_method_map_covers_the_canonical_inventory(self):
        from core.account_erasure_worker import _STAGE_METHODS

        self.assertEqual(set(_STAGE_METHODS), set(ERASURE_STAGES))
        for method_name in _STAGE_METHODS.values():
            with self.subTest(method=method_name):
                self.assertTrue(callable(getattr(AccountErasureCoordinator, method_name, None)))
    def test_requires_trusted_coordinator_type(self):
        with self.assertRaisesRegex(TypeError, "trusted_account_erasure_coordinator_required"):
            AccountErasureWorker(object())


if __name__ == "__main__":
    unittest.main()
