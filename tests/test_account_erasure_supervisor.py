import unittest
from unittest.mock import Mock

from core.account_erasure_coordinator import AccountErasureCoordinator
from core.account_erasure_ledger import AccountErasureLedger, ERASURE_STAGES
from core.account_erasure_supervisor import AccountErasureSupervisor


class FakeCoordinator(AccountErasureCoordinator):
    def __init__(self, ledger, result=None):
        self.ledger = ledger
        self.run_session_revocation_stage = Mock(return_value=result or {
            "stage_name": ERASURE_STAGES[0], "status": "completed",
        })


class AccountErasureSupervisorTests(unittest.TestCase):
    def setUp(self):
        self.ledger = Mock(spec=AccountErasureLedger)
        self.requests = [
            {"request_id": "request-a", "status": "pending"},
            {"request_id": "request-b", "status": "pending"},
        ]
        self.ledger.list_owner_requests.return_value = self.requests
        self.ledger.get_request.return_value = {
            "stages": [
                {"stage_name": name, "status": "pending"}
                for name in ERASURE_STAGES
            ],
        }
        self.coordinator = FakeCoordinator(self.ledger)
        self.factory = Mock(return_value=self.coordinator)
        self.owner_provider = Mock(return_value="owner-a")
        self.supervisor = AccountErasureSupervisor(
            self.ledger, self.factory, self.owner_provider, request_limit=2,
        )

    def test_service_cycle_counts_completed_stage_results(self):
        self.ledger.list_dispatchable_requests.return_value = [{
            "owner_id": "owner-a",
            "request_id": "service-request",
            "request_status": "accepted",
            "stage_name": ERASURE_STAGES[0],
            "stage_status": "pending",
        }]
        self.ledger.get_request.return_value = {
            "stages": [
                {"stage_name": name, "status": "pending"}
                for name in ERASURE_STAGES
            ],
        }
        self.coordinator.run_session_revocation_stage = Mock(return_value={
            "stage_name": ERASURE_STAGES[0],
            "status": "completed",
            "dispatched": True,
        })

        report = self.supervisor.run_service_cycle()

        self.assertEqual(report.dispatched_count, 1)
        self.assertEqual(report.completed_count, 1)
        self.assertEqual(report.failed_count, 0)
        self.assertEqual(report.blocked_count, 0)
        self.ledger.list_dispatchable_requests.assert_called_once_with(
            limit=2, include_failed=False,
        )

    def test_cycle_is_bounded_and_dispatches_one_stage_per_request(self):
        report = self.supervisor.run_cycle()
        self.assertEqual(report.request_ids, ("request-a", "request-b"))
        self.assertEqual(report.dispatched_count, 2)
        self.assertEqual(report.blocked_count, 0)
        self.ledger.list_owner_requests.assert_called_once_with(
            owner_id="owner-a", limit=2,
        )
        self.assertEqual(self.factory.call_count, 2)
        self.assertEqual(self.coordinator.run_session_revocation_stage.call_count, 2)

    def test_newly_accepted_request_is_dispatchable(self):
        self.requests[:] = [
            {"request_id": "new-request", "status": "accepted"},
        ]
        report = self.supervisor.run_cycle()
        self.assertEqual(report.request_ids, ("new-request",))
        self.assertEqual(report.dispatched_count, 1)
        self.factory.assert_called_once_with("owner-a")
        self.coordinator.run_session_revocation_stage.assert_called_once_with(
            owner_id="owner-a", request_id="new-request",
        )

    def test_no_authenticated_owner_is_an_idle_noop(self):
        self.owner_provider.return_value = None
        report = self.supervisor.run_cycle()
        self.assertTrue(report.idle)
        self.assertEqual(report.request_ids, ())
        self.assertEqual(report.dispatched_count, 0)
        self.assertEqual(report.completed_count, 0)
        self.assertEqual(report.failed_count, 0)
        self.assertEqual(report.blocked_count, 0)
        self.assertEqual(report.waiting_count, 0)
        self.ledger.list_owner_requests.assert_not_called()

    def test_rejects_invalid_owner_before_listing_requests(self):
        self.owner_provider.return_value = "owner-a\x00other"
        with self.assertRaisesRegex(ValueError, "authenticated_owner_identity_invalid"):
            self.supervisor.run_cycle()
        self.ledger.list_owner_requests.assert_not_called()

    def test_rejects_coordinator_bound_to_another_ledger(self):
        self.factory.return_value = FakeCoordinator(Mock(spec=AccountErasureLedger))
        with self.assertRaisesRegex(TypeError, "trusted_owner_scoped_coordinator_required"):
            self.supervisor.run_cycle()

    def test_reports_blocked_and_waiting_without_retrying_or_stealing(self):
        self.requests[:] = [
            {"request_id": "blocked", "status": "partially_blocked"},
            {"request_id": "running", "status": "in_progress"},
        ]
        worker_coordinator = FakeCoordinator(self.ledger)
        worker_coordinator.run_session_revocation_stage = Mock(return_value={
            "stage_name": ERASURE_STAGES[0],
            "status": "blocked", "dispatched": False,
        })
        self.factory.return_value = worker_coordinator
        pending = [
            {"stage_name": name, "status": "pending"}
            for name in ERASURE_STAGES
        ]
        running = [
            {"stage_name": name,
             "status": "completed" if index == 0 else
                       "running" if index == 1 else "pending"}
            for index, name in enumerate(ERASURE_STAGES)
        ]
        self.ledger.get_request.side_effect = [
            {"stages": pending},
            {"stages": running},
        ]
        report = self.supervisor.run_cycle()
        self.assertEqual(report.blocked_count, 1)
        self.assertEqual(report.waiting_count, 1)
        self.assertEqual(worker_coordinator.run_session_revocation_stage.call_count, 1)

    def test_failed_request_is_not_retried_without_explicit_policy(self):
        self.requests[:] = [{"request_id": "failed", "status": "failed"}]
        report = self.supervisor.run_cycle()
        self.assertEqual(report.failed_count, 1)
        self.assertEqual(report.dispatched_count, 0)
        self.factory.assert_not_called()
        self.assertFalse(report.idle)

    def test_explicit_retry_policy_dispatches_failed_request(self):
        self.requests[:] = [{"request_id": "failed", "status": "failed"}]
        worker_coordinator = FakeCoordinator(self.ledger, {
            "stage_name": ERASURE_STAGES[0], "status": "failed",
        })
        self.factory.return_value = worker_coordinator
        supervisor = AccountErasureSupervisor(
            self.ledger, self.factory, self.owner_provider,
            request_limit=2, retry_failed_requests=True,
        )
        report = supervisor.run_cycle()
        self.assertEqual(report.failed_count, 1)
        self.assertEqual(report.dispatched_count, 1)
        self.assertFalse(report.idle)

    def test_retry_policy_requires_literal_boolean(self):
        for value in (None, 0, 1, "true"):
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, "retry_failed_requests_must_be_boolean"):
                    AccountErasureSupervisor(
                        self.ledger, self.factory, self.owner_provider,
                        retry_failed_requests=value,
                    )


    def test_owner_provider_failure_is_redacted(self):
        self.owner_provider.side_effect = RuntimeError("private identity backend detail")
        with self.assertRaisesRegex(
            RuntimeError, "authenticated_owner_provider_unavailable"
        ) as raised:
            self.supervisor.run_cycle()
        self.assertIsNone(raised.exception.__cause__)
        self.assertTrue(raised.exception.__suppress_context__)
        self.ledger.list_owner_requests.assert_not_called()

    def test_request_listing_failure_is_redacted(self):
        self.ledger.list_owner_requests.side_effect = RuntimeError(
            "private ledger backend detail"
        )
        with self.assertRaisesRegex(
            RuntimeError, "erasure_request_listing_unavailable"
        ) as raised:
            self.supervisor.run_cycle()
        self.assertIsNone(raised.exception.__cause__)
        self.assertTrue(raised.exception.__suppress_context__)
        self.factory.assert_not_called()

    def test_coordinator_failure_is_redacted_without_leaking_backend_detail(self):
        self.factory.side_effect = RuntimeError("private coordinator detail")
        with self.assertRaisesRegex(
            RuntimeError, "owner_erasure_coordinator_unavailable"
        ) as raised:
            self.supervisor.run_cycle()
        self.assertNotIn("private coordinator detail", str(raised.exception))
        self.assertIsNone(raised.exception.__cause__)
        self.assertTrue(raised.exception.__suppress_context__)

    def test_stage_dispatch_failure_is_redacted(self):
        self.coordinator.run_session_revocation_stage.side_effect = RuntimeError(
            "private provider adapter detail"
        )
        with self.assertRaisesRegex(
            RuntimeError, "owner_erasure_stage_dispatch_unavailable"
        ) as raised:
            self.supervisor.run_cycle()
        self.assertNotIn("private provider adapter detail", str(raised.exception))
        self.assertIsNone(raised.exception.__cause__)
        self.assertTrue(raised.exception.__suppress_context__)



    def test_malformed_later_request_prevents_any_stage_dispatch(self):
        self.requests[:] = [
            {"request_id": "valid-first", "status": "pending"},
            {"request_id": "", "status": "pending"},
        ]
        with self.assertRaisesRegex(
            RuntimeError, "erasure_request_summary_invalid"
        ):
            self.supervisor.run_cycle()
        self.factory.assert_not_called()
        self.coordinator.run_session_revocation_stage.assert_not_called()

    def test_nul_request_id_prevents_any_stage_dispatch(self):
        self.requests[:] = [
            {"request_id": "bad\x00id", "status": "pending"},
        ]
        with self.assertRaisesRegex(
            RuntimeError, "erasure_request_summary_invalid"
        ):
            self.supervisor.run_cycle()
        self.factory.assert_not_called()

    def test_duplicate_request_ids_prevent_any_stage_dispatch(self):
        self.requests[:] = [
            {"request_id": "same-request", "status": "pending"},
            {"request_id": "same-request", "status": "accepted"},
        ]
        with self.assertRaisesRegex(
            RuntimeError, "erasure_request_batch_duplicate_request"
        ):
            self.supervisor.run_cycle()
        self.factory.assert_not_called()
        self.coordinator.run_session_revocation_stage.assert_not_called()

    def test_unknown_later_status_prevents_any_stage_dispatch(self):
        self.requests[:] = [
            {"request_id": "valid-first", "status": "pending"},
            {"request_id": "bad-status", "status": "unknown"},
        ]
        with self.assertRaisesRegex(RuntimeError, "erasure_request_status_invalid"):
            self.supervisor.run_cycle()
        self.factory.assert_not_called()
        self.coordinator.run_session_revocation_stage.assert_not_called()

    def test_non_string_later_status_prevents_any_stage_dispatch(self):
        self.requests[:] = [
            {"request_id": "valid-first", "status": "pending"},
            {"request_id": "bad-status", "status": ["pending"]},
        ]
        with self.assertRaisesRegex(RuntimeError, "erasure_request_status_invalid"):
            self.supervisor.run_cycle()
        self.factory.assert_not_called()
        self.coordinator.run_session_revocation_stage.assert_not_called()


    def test_close_prevents_future_cycles(self):
        self.supervisor.close()
        with self.assertRaisesRegex(RuntimeError, "account_erasure_supervisor_closed"):
            self.supervisor.run_cycle()

    def test_rejects_invalid_limits(self):
        for limit in (0, 101, True):
            with self.subTest(limit=limit):
                with self.assertRaises(ValueError):
                    AccountErasureSupervisor(
                        self.ledger, self.factory, self.owner_provider,
                        request_limit=limit,
                    )


    def test_service_cycle_dispatches_after_user_session_is_gone(self):
        self.owner_provider.return_value = None
        self.ledger.list_dispatchable_requests.return_value = [{
            "owner_id": "owner-a", "request_id": "request-a",
            "request_status": "in_progress", "stage_name": ERASURE_STAGES[1],
            "stage_status": "pending",
        }]
        self.ledger.get_request.return_value = {
            "stages": [
                {"stage_name": name,
                 "status": "completed" if index == 0 else "pending"}
                for index, name in enumerate(ERASURE_STAGES)
            ],
        }
        self.coordinator.run_active_work_fence_stage = Mock(return_value={
            "stage_name": ERASURE_STAGES[1], "status": "completed",
        })
        report = self.supervisor.run_service_cycle()
        self.assertEqual(report.request_ids, ("request-a",))
        self.assertEqual(report.dispatched_count, 1)
        self.owner_provider.assert_not_called()
        self.ledger.list_dispatchable_requests.assert_called_once_with(
            limit=2, include_failed=False,
        )
        self.factory.assert_called_once_with("owner-a")
        self.coordinator.run_active_work_fence_stage.assert_called_once_with(
            owner_id="owner-a", request_id="request-a",
        )

    def test_service_cycle_validates_entire_queue_before_dispatch(self):
        self.ledger.list_dispatchable_requests.return_value = [
            {"owner_id": "owner-a", "request_id": "valid",
             "request_status": "accepted", "stage_name": ERASURE_STAGES[0],
             "stage_status": "pending"},
            {"owner_id": "owner-b", "request_id": "bad",
             "request_status": "accepted", "stage_name": "unknown",
             "stage_status": "pending"},
        ]
        with self.assertRaisesRegex(RuntimeError, "erasure_service_queue_invalid"):
            self.supervisor.run_service_cycle()
        self.factory.assert_not_called()
        self.coordinator.run_session_revocation_stage.assert_not_called()

    def test_service_cycle_never_retries_failed_requests_without_policy(self):
        self.ledger.list_dispatchable_requests.return_value = [{
            "owner_id": "owner-a", "request_id": "failed",
            "request_status": "failed", "stage_name": ERASURE_STAGES[0],
            "stage_status": "failed",
        }]
        with self.assertRaisesRegex(RuntimeError, "erasure_service_queue_policy_violation"):
            self.supervisor.run_service_cycle()
        self.factory.assert_not_called()


    def test_service_cycle_rejects_coordinator_bound_to_another_ledger(self):
        self.ledger.list_dispatchable_requests.return_value = [{
            "owner_id": "owner-a", "request_id": "request-a",
            "request_status": "accepted", "stage_name": ERASURE_STAGES[0],
            "stage_status": "pending",
        }]
        foreign_coordinator = FakeCoordinator(Mock(spec=AccountErasureLedger))
        self.factory.return_value = foreign_coordinator

        with self.assertRaisesRegex(
            TypeError, "trusted_owner_scoped_coordinator_required"
        ):
            self.supervisor.run_service_cycle()

        foreign_coordinator.run_session_revocation_stage.assert_not_called()


if __name__ == "__main__":
    unittest.main()
