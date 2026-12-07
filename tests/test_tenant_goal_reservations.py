"""Tests for durable tenant-scoped goal submission reservations."""
from __future__ import annotations

import hashlib
import tempfile
import threading
import unittest
from pathlib import Path

from automation.task_ownership import TaskOwnerContext
from automation.tenant_goal_reservations import (
    GoalSubmissionInProgress,
    GoalSubmissionReservationError,
    TenantGoalReservationStore,
)
from automation.workflow_store import WorkflowConflict


class TenantGoalReservationStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.owner = TaskOwnerContext("tenant-a", "owner-a")
        self.other = TaskOwnerContext("tenant-b", "owner-b")
        self.store = TenantGoalReservationStore(
            Path(self.tmp.name) / "goal-reservations.sqlite3",
            authorize=lambda actor, action, resource: (
                action == "agent:plan" and actor in {"owner-a", "owner-b", "planner"}
            ),
        )
        self.digest = hashlib.sha256(b"build a report").hexdigest()

    def tearDown(self):
        self.tmp.cleanup()

    def reserve(self, owner=None, key="request-1", digest=None):
        return self.store.reserve(
            owner=owner or self.owner,
            actor_id="planner",
            idempotency_key=key,
            goal_digest=digest or self.digest,
        )

    def test_only_one_concurrent_caller_acquires_reservation(self):
        barrier = threading.Barrier(2)
        results = []
        errors = []

        def contender():
            barrier.wait()
            try:
                results.append(self.reserve())
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=contender) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=5)

        self.assertEqual(sum(item.acquired for item in results), 1)
        self.assertEqual(sum(isinstance(exc, GoalSubmissionInProgress) for exc in errors), 1)
        self.assertFalse(any(thread.is_alive() for thread in threads))

    def test_same_key_different_goal_conflicts(self):
        self.reserve()
        other_digest = hashlib.sha256(b"delete a database").hexdigest()
        with self.assertRaises(WorkflowConflict):
            self.reserve(digest=other_digest)

    def test_reservations_are_isolated_by_tenant_and_principal(self):
        first = self.reserve()
        second = self.reserve(owner=self.other)
        self.assertTrue(first.acquired)
        self.assertTrue(second.acquired)
        self.assertNotEqual(first.token, second.token)

    def test_completion_is_idempotently_observed_and_stale_token_rejected(self):
        first = self.reserve()
        self.store.complete(
            owner=self.owner, actor_id="planner", idempotency_key="request-1",
            token=first.token, plan_id="plan-123",
        )
        replay = self.reserve()
        self.assertFalse(replay.acquired)
        self.assertEqual(replay.plan_id, "plan-123")
        with self.assertRaises(GoalSubmissionReservationError):
            self.store.complete(
                owner=self.owner, actor_id="planner", idempotency_key="request-1",
                token=first.token, plan_id="plan-other",
            )

    def test_known_failure_can_release_and_retry_but_old_token_cannot_complete(self):
        first = self.reserve()
        self.store.release(
            owner=self.owner, actor_id="planner", idempotency_key="request-1",
            token=first.token,
        )
        second = self.reserve()
        self.assertTrue(second.acquired)
        self.assertEqual(second.attempt, 2)
        with self.assertRaises(GoalSubmissionReservationError):
            self.store.complete(
                owner=self.owner, actor_id="planner", idempotency_key="request-1",
                token=first.token, plan_id="stale",
            )

    def test_authorization_fails_closed(self):
        denied = TenantGoalReservationStore(
            Path(self.tmp.name) / "denied.sqlite3",
            authorize=lambda actor, action, resource: 1,
        )
        with self.assertRaises(PermissionError):
            denied.reserve(
                owner=self.owner, actor_id="planner", idempotency_key="denied",
                goal_digest=self.digest,
            )

    def test_crashed_reservation_is_not_stolen_automatically(self):
        first = self.reserve()
        with self.assertRaises(GoalSubmissionInProgress):
            self.reserve()
        self.assertTrue(first.token)


if __name__ == "__main__":
    unittest.main()
