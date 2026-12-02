from __future__ import annotations

import unittest

from core.execution_gate_provisioning_recovery import recover_provisioning_reservation


class FakeStore:
    def __init__(self, state="provisioning"):
        self.reservation = {"reservation_id": "a" * 64, "state": state,
                            "container_name": "yuki-gate-" + "b" * 32}
        self.marked = []
        self.finalized = []

    def get_execution_provisioning_reservation(self, reservation_id):
        return self.reservation if reservation_id == self.reservation["reservation_id"] else None

    def mark_execution_provisioning_reconciliation_required(self, reservation_id, **kwargs):
        self.marked.append((reservation_id, kwargs))
        self.reservation["state"] = "reconciliation_required"

    def finalize_absent_execution_provisioning_reservation(self, reservation_id, **kwargs):
        self.finalized.append((reservation_id, kwargs))
        self.reservation["state"] = "terminal"
        return {"task_state": "interrupted"}


class FakeDocker:
    def __init__(self, matches=None, inspected=None, removed=True, lookup_error=None):
        self.matches = matches or []
        self.inspected = inspected or {
            "name": "/yuki-gate-" + "b" * 32, "running": False,
            "status": "created", "restart_count": 0,
            "daemon_inspect": {"State": {"Pid": 0}},
        }
        self.removed = removed
        self.lookup_error = lookup_error
        self.removed_ids = []
        self.lookup_calls = 0
        self.post_cleanup_matches = []

    def find_containers_by_reservation(self, *, reservation_id):
        self.lookup_calls += 1
        if self.lookup_error:
            raise self.lookup_error
        if self.lookup_calls > 1 and self.removed_ids:
            return self.post_cleanup_matches
        return self.matches

    def inspect_reservation_container(self, *, container_id, reservation_id):
        return self.inspected

    def remove_container(self, *, container_id):
        self.removed_ids.append(container_id)
        return self.removed


class ProvisioningRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.store = FakeStore()
        self.reservation_id = "a" * 64
        self.container_id = "c" * 64

    def test_zero_matches_remain_unresolved_without_create_fence(self):
        docker = FakeDocker()
        result = recover_provisioning_reservation(
            store=self.store, docker=docker, reservation_id=self.reservation_id,
            verify_identity=lambda _reservation, _inspect: self.fail("must not inspect"),
        )
        self.assertEqual(result["state"], "reconciliation_required")
        self.assertEqual(result["reason"], "zero_matches_create_not_fenced")
        self.assertEqual(self.store.finalized, [])
        self.assertEqual(docker.removed_ids, [])

    def test_multiple_matches_remain_unresolved_without_deletion(self):
        docker = FakeDocker(matches=[self.container_id, "d" * 64])
        result = recover_provisioning_reservation(
            store=self.store, docker=docker, reservation_id=self.reservation_id,
            verify_identity=lambda _reservation, _inspect: True,
        )
        self.assertEqual(result["reason"], "multiple_label_matches")
        self.assertEqual(self.store.reservation["state"], "reconciliation_required")
        self.assertEqual(docker.removed_ids, [])

    def test_single_match_requires_complete_identity_verifier(self):
        docker = FakeDocker(matches=[self.container_id])
        result = recover_provisioning_reservation(
            store=self.store, docker=docker, reservation_id=self.reservation_id,
            verify_identity=lambda _reservation, _inspect: False,
        )
        self.assertEqual(result["state"], "reconciliation_required")
        self.assertEqual(docker.removed_ids, [])

    def test_single_verified_match_is_removed_only_by_exact_daemon_id(self):
        docker = FakeDocker(matches=[self.container_id])
        result = recover_provisioning_reservation(
            store=self.store, docker=docker, reservation_id=self.reservation_id,
            verify_identity=lambda reservation, inspected: (
                reservation["container_name"] == inspected["name"].lstrip("/")
            ),
        )
        self.assertEqual(result["state"], "reconciliation_required")
        self.assertEqual(result["reason"], "cleanup_complete_create_not_fenced")
        self.assertEqual(docker.removed_ids, [self.container_id])
        self.assertEqual(self.store.finalized, [])
        self.assertEqual(docker.lookup_calls, 2)

    def test_daemon_lookup_error_never_finalizes_reservation(self):
        from core.execution_gate_docker_lifecycle import ExecutionGateDockerLifecycleError
        docker = FakeDocker(lookup_error=ExecutionGateDockerLifecycleError("daemon unavailable"))
        result = recover_provisioning_reservation(
            store=self.store, docker=docker, reservation_id=self.reservation_id,
            verify_identity=lambda _reservation, _inspect: True,
        )
        self.assertEqual(result["state"], "reconciliation_required")
        self.assertEqual(self.store.finalized, [])

    def test_reserved_name_mismatch_never_removes_container(self):
        docker = FakeDocker(matches=[self.container_id], inspected={"name": "/foreign-container"})
        result = recover_provisioning_reservation(
            store=self.store, docker=docker, reservation_id=self.reservation_id,
            verify_identity=lambda _reservation, _inspect: True,
        )
        self.assertEqual(result["state"], "reconciliation_required")
        self.assertEqual(docker.removed_ids, [])


    def test_post_cleanup_label_lookup_must_confirm_zero_matches(self):
        docker = FakeDocker(matches=[self.container_id])
        docker.post_cleanup_matches = ["d" * 64]
        result = recover_provisioning_reservation(
            store=self.store, docker=docker, reservation_id=self.reservation_id,
            verify_identity=lambda _reservation, _inspect: True,
        )
        self.assertEqual(result["state"], "reconciliation_required")
        self.assertEqual(result["reason"], "post_cleanup_label_lookup_unverified")
        self.assertEqual(docker.removed_ids, [self.container_id])
        self.assertEqual(self.store.finalized, [])

    def test_malformed_discovery_id_is_not_inspected_or_removed(self):
        docker = FakeDocker(matches=["short-id"])
        result = recover_provisioning_reservation(
            store=self.store, docker=docker, reservation_id=self.reservation_id,
            verify_identity=lambda _reservation, _inspect: True,
        )
        self.assertEqual(result["state"], "reconciliation_required")
        self.assertEqual(docker.removed_ids, [])
        self.assertEqual(self.store.finalized, [])

    def test_disappearing_container_remains_unresolved_without_create_fence(self):
        from core.execution_gate_docker_lifecycle import DockerGateContainerNotFound
        class DisappearingDocker(FakeDocker):
            def find_containers_by_reservation(self, *, reservation_id):
                self.lookup_calls += 1
                return [self.matches[0]] if self.lookup_calls == 1 else []

            def inspect_reservation_container(self, *, container_id, reservation_id):
                raise DockerGateContainerNotFound("gone")
        docker = DisappearingDocker(matches=[self.container_id])
        result = recover_provisioning_reservation(
            store=self.store, docker=docker, reservation_id=self.reservation_id,
            verify_identity=lambda _reservation, _inspect: True,
        )
        self.assertEqual(result["state"], "reconciliation_required")
        self.assertEqual(result["reason"], "container_disappeared_create_not_fenced")
        self.assertEqual(docker.lookup_calls, 2)
        self.assertEqual(docker.removed_ids, [])
        self.assertEqual(self.store.finalized, [])


    def test_running_or_restarted_container_is_never_auto_removed(self):
        inspected = {
            "name": "/yuki-gate-" + "b" * 32, "running": True,
            "status": "running", "restart_count": 1,
            "daemon_inspect": {"State": {"Pid": 456}},
        }
        docker = FakeDocker(matches=[self.container_id], inspected=inspected)
        result = recover_provisioning_reservation(
            store=self.store, docker=docker, reservation_id=self.reservation_id,
            verify_identity=lambda _reservation, _inspect: self.fail("must not invoke verifier"),
        )
        self.assertEqual(result["reason"], "container_not_in_waiting_state")
        self.assertEqual(docker.removed_ids, [])
        self.assertEqual(self.store.finalized, [])


if __name__ == "__main__":
    unittest.main()