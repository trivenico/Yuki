"""Security and lifecycle tests for the paired-device task queue."""
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from core.device_pairing import DevicePairingService
from core.device_task_queue import DeviceTaskQueue


class DeviceTaskQueueTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.database = Path(self.tmp.name) / "yuki.sqlite"
        self.pairing = DevicePairingService(self.database)
        self.queue = DeviceTaskQueue(
            self.database, self.pairing,
            capability_authorizer=lambda owner, device, capability: capability == "workspace.read",
        )
        challenge = self.pairing.create_pairing_challenge("owner-a")
        self.device_a = self.pairing.pair_device(challenge.code, "Windows laptop")
        challenge_b = self.pairing.create_pairing_challenge("owner-b")
        self.device_b = self.pairing.pair_device(challenge_b.code, "Other laptop")

    def _create(self, **overrides):
        values = dict(
            task_kind="workspace.inspect", required_capability="workspace.read",
            target_mode="this_device_only", device_id=self.device_a.device.device_id,
            payload={"workspace_id": "ws-1", "operation": "list_selected_files"},
            idempotency_key="request-00000001",
        )
        values.update(overrides)
        return self.queue.create_task("owner-a", **values)

    def test_claim_and_complete_uses_one_time_fenced_lease(self):
        task = self._create()
        claimed = self.queue.claim_next(self.device_a.token)
        self.assertEqual(claimed.task_id, task.task_id)
        self.assertNotIn("lease_token", claimed.public_dict())
        completed = self.queue.complete_task(
            self.device_a.token, task.task_id, lease_token=claimed.lease_token,
            result={"files": ["README.md"]},
        )
        self.assertEqual(completed.status, "succeeded")
        self.assertEqual(self.queue.get_task("owner-a", task.task_id).payload, task.payload)

    def test_wrong_owner_cannot_enqueue_for_another_device(self):
        with self.assertRaises(PermissionError):
            self.queue.create_task(
                "owner-a", task_kind="workspace.inspect",
                required_capability="workspace.read", target_mode="this_device_only",
                device_id=self.device_b.device.device_id, payload={},
                idempotency_key="request-00000002",
            )

    def test_any_approved_routes_only_within_authenticated_owner(self):
        task = self._create(target_mode="any_approved", device_id=None,
                            idempotency_key="request-00000003")
        self.assertIsNone(self.queue.claim_next(self.device_b.token))
        claimed = self.queue.claim_next(self.device_a.token)
        self.assertEqual(claimed.task_id, task.task_id)

    def test_any_approved_lease_is_fenced_and_marked_unknown_on_revoke(self):
        task = self._create(target_mode="any_approved", device_id=None,
                            idempotency_key="request-shared-0001")
        claimed = self.queue.claim_next(self.device_a.token)
        self.assertEqual(claimed.task_id, task.task_id)
        self.assertTrue(self.pairing.revoke_device("owner-a", self.device_a.device.device_id))
        recovered = self.queue.get_task("owner-a", task.task_id)
        self.assertEqual(recovered.status, "failed")
        self.assertEqual(recovered.error_code, "device_revoked_outcome_unknown")
        with self.assertRaises(PermissionError):
            self.queue.complete_task(
                self.device_a.token, task.task_id, lease_token=claimed.lease_token,
                result={"stale": True},
            )
        second_challenge = self.pairing.create_pairing_challenge("owner-a")
        second_device = self.pairing.pair_device(second_challenge.code, "Windows desktop")
        self.assertIsNone(self.queue.claim_next(second_device.token))

    def test_persistent_grant_authorizer_reuses_queue_transaction(self):
        from core.device_capability_grants import DeviceCapabilityGrantStore

        grants = DeviceCapabilityGrantStore(
            self.database, self.pairing,
            allowed_capabilities={"workspace.read"},
        )
        authorized_queue = DeviceTaskQueue(
            self.database, self.pairing, capability_authorizer=grants,
        )
        grant = grants.grant(
            "owner-a", self.device_a.device.device_id, "workspace.read",
            actor_id="owner-a", expires_in_seconds=600,
        )
        task = self._create(idempotency_key="request-grant-auth-01")
        claimed = authorized_queue.claim_next(self.device_a.token)
        self.assertIsNotNone(claimed)
        self.assertEqual(claimed.task_id, task.task_id)

        self.assertTrue(grants.revoke("owner-a", grant["grant_id"], actor_id="owner-a"))
        with self.assertRaisesRegex(PermissionError, "not_authorized"):
            authorized_queue.complete_task(
                self.device_a.token, task.task_id, lease_token=claimed.lease_token,
                result={"files": []},
            )
        revoked = authorized_queue.get_task("owner-a", task.task_id)
        self.assertEqual(revoked.status, "failed")
        self.assertEqual(revoked.error_code, "capability_revoked_outcome_unknown")
        with self.assertRaisesRegex(ValueError, "lease"):
            authorized_queue.complete_task(
                self.device_a.token, task.task_id, lease_token=claimed.lease_token,
                result={"late": True},
            )

    def test_capability_is_deny_by_default(self):
        queue = DeviceTaskQueue(self.database, self.pairing)
        task = self._create(idempotency_key="request-00000004")
        self.assertIsNone(queue.claim_next(self.device_a.token))
        self.assertEqual(self.queue.get_task("owner-a", task.task_id).status, "queued")

    def test_target_modes_reject_cloud_and_local_only(self):
        for target in ("cloud_only", "local_only", "automatic"):
            with self.subTest(target=target), self.assertRaises(ValueError):
                self._create(target_mode=target, device_id=None,
                             idempotency_key="request-" + target.replace("_", "-") + "0000")

    def test_idempotency_conflict_and_replay(self):
        first = self._create()
        replay = self._create()
        self.assertEqual(first.task_id, replay.task_id)
        with self.assertRaisesRegex(ValueError, "idempotency_key_conflict"):
            self._create(payload={"different": True})

    def test_cancel_invalidates_lease(self):
        task = self._create()
        claimed = self.queue.claim_next(self.device_a.token)
        self.assertTrue(self.queue.cancel_task("owner-a", task.task_id))
        with self.assertRaisesRegex(ValueError, "lease"):
            self.queue.complete_task(
                self.device_a.token, task.task_id, lease_token=claimed.lease_token,
                result={"late": True},
            )

    def test_expired_lease_is_unknown_not_automatically_replayed(self):
        task = self._create(idempotency_key="request-expired-lease-01")
        claimed = self.queue.claim_next(self.device_a.token)
        self.assertEqual(claimed.task_id, task.task_id)
        with closing(sqlite3.connect(self.database)) as db:
            db.execute(
                "UPDATE device_tasks SET lease_expires_at=? WHERE task_id=?",
                ("2000-01-01T00:00:00+00:00", task.task_id),
            )
            db.commit()
        self.assertIsNone(self.queue.claim_next(self.device_a.token))
        stored = self.queue.get_task("owner-a", task.task_id)
        self.assertEqual(stored.status, "failed")
        self.assertEqual(stored.error_code, "lease_outcome_unknown")

    def test_expired_lease_on_offline_device_is_fenced_before_other_device_claims(self):
        challenge = self.pairing.create_pairing_challenge("owner-a")
        second = self.pairing.pair_device(challenge.code, "Second Windows laptop")
        task = self._create(
            target_mode="any_approved", device_id=None,
            idempotency_key="request-offline-device-01",
        )
        claimed = self.queue.claim_next(self.device_a.token)
        self.assertEqual(claimed.task_id, task.task_id)
        with closing(sqlite3.connect(self.database)) as db:
            db.execute(
                "UPDATE device_tasks SET lease_expires_at=? WHERE task_id=?",
                ("2000-01-01T00:00:00+00:00", task.task_id),
            )
            db.commit()
        # The second device's poll must expire the stale lease globally, but
        # must not replay a task whose first execution outcome is unknown.
        self.assertIsNone(self.queue.claim_next(second.token))
        stored = self.queue.get_task("owner-a", task.task_id)
        self.assertEqual(stored.status, "failed")
        self.assertEqual(stored.error_code, "lease_outcome_unknown")
        with self.assertRaisesRegex(ValueError, "lease"):
            self.queue.complete_task(
                self.device_a.token, task.task_id, lease_token=claimed.lease_token,
                result={"late": True},
            )

    def test_revoke_cancels_device_bound_tasks(self):
        task = self._create()
        self.assertTrue(self.pairing.revoke_device("owner-a", self.device_a.device.device_id))
        self.assertEqual(self.queue.get_task("owner-a", task.task_id).status, "cancelled")
        with self.assertRaises(PermissionError):
            self.queue.claim_next(self.device_a.token)

    def test_payload_limit_and_non_json_values_rejected(self):
        with self.assertRaisesRegex(ValueError, "payload_too_large"):
            self._create(payload={"large": "x" * 70_000})
        with self.assertRaisesRegex(ValueError, "json_serializable"):
            self._create(payload={"not_json": object()})


if __name__ == "__main__":
    unittest.main()
