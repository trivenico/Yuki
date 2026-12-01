"""Fail-closed recovery orchestration for pre-authorization Docker reservations."""
from __future__ import annotations

from typing import Any, Callable

from core.execution_gate_docker_lifecycle import (
    DockerGateContainerNotFound, DockerGateContainerClient,
    ExecutionGateDockerLifecycleError,
)


class ProvisioningRecoveryError(RuntimeError):
    """A provisioning reservation could not be safely reconciled."""


def recover_provisioning_reservation(
    *, store: Any, docker: DockerGateContainerClient, reservation_id: str,
    verify_identity: Callable[[dict[str, object], dict[str, Any]], bool],
    actor: str = "trusted-execution-supervisor",
) -> dict[str, object]:
    """Reconcile one reservation without ever selecting by container name.

    `verify_identity` must be a trusted supervisor-owned verifier. It receives
    the persisted reservation and daemon-inspected container result and must
    validate the complete immutable create contract (image, labels, entrypoint,
    command, mounts, user, namespaces, capabilities, resource limits and gate
    state) before returning True. A caller-supplied ad-hoc predicate is not a
    security boundary; this function is only safe when wired to that verifier.
    """
    if not callable(verify_identity):
        raise TypeError("a trusted complete-identity verifier is required")
    reservation = store.get_execution_provisioning_reservation(reservation_id)
    if reservation is None:
        raise ProvisioningRecoveryError("provisioning reservation does not exist")
    if reservation["state"] not in {"provisioning", "reconciliation_required"}:
        raise ProvisioningRecoveryError("reservation is not unresolved")
    try:
        matches = docker.find_containers_by_reservation(reservation_id=reservation_id)
    except ExecutionGateDockerLifecycleError:
        if reservation["state"] == "provisioning":
            store.mark_execution_provisioning_reconciliation_required(
                reservation_id, failure_code="label_lookup_unavailable", actor=actor,
            )
        return {"reservation_id": reservation_id, "state": "reconciliation_required",
                "reason": "daemon_state_unknown"}
    if len(matches) == 0:
        if reservation["state"] == "provisioning":
            store.mark_execution_provisioning_reconciliation_required(
                reservation_id, failure_code="container_not_found", actor=actor,
            )
        result = store.finalize_absent_execution_provisioning_reservation(
            reservation_id,
            evidence={"label_lookup_completed": True, "match_count": 0,
                      "daemon_absent": True, "lookup_method": "exact_reservation_label"},
            actor=actor,
        )
        return {"reservation_id": reservation_id, "state": "terminal",
                "task_state": result["task_state"], "reason": "confirmed_absent"}
    if len(matches) != 1:
        if reservation["state"] == "provisioning":
            store.mark_execution_provisioning_reconciliation_required(
                reservation_id, failure_code="multiple_label_matches", actor=actor,
            )
        return {"reservation_id": reservation_id, "state": "reconciliation_required",
                "reason": "multiple_label_matches", "match_count": len(matches)}
    container_id = matches[0]
    try:
        inspected = docker.inspect_reservation_container(
            container_id=container_id, reservation_id=reservation_id,
        )
        if inspected.get("name") != "/" + reservation["container_name"]:
            raise ProvisioningRecoveryError("daemon container name does not match reserved name")
        if verify_identity(reservation, inspected) is not True:
            raise ProvisioningRecoveryError("complete daemon create identity verification failed")
        removed = docker.remove_container(container_id=container_id)
        if removed is not True:
            raise ProvisioningRecoveryError("exact-ID container removal was not verified")
    except (DockerGateContainerNotFound, ExecutionGateDockerLifecycleError, ProvisioningRecoveryError):
        if reservation["state"] == "provisioning":
            store.mark_execution_provisioning_reconciliation_required(
                reservation_id, failure_code="container_identity_or_cleanup_unverified", actor=actor,
            )
        return {"reservation_id": reservation_id, "state": "reconciliation_required",
                "reason": "identity_or_cleanup_unverified", "container_id": container_id}
    result = store.finalize_absent_execution_provisioning_reservation(
        reservation_id,
        evidence={"label_lookup_completed": True, "match_count": 1,
                  "daemon_absent": True, "cleanup_method": "exact_container_id",
                  "cleanup_verified": True, "container_id": container_id,
                  "lookup_method": "exact_reservation_label"},
        actor=actor,
    )
    return {"reservation_id": reservation_id, "state": "terminal",
            "task_state": result["task_state"], "reason": "exact_id_removed",
            "container_id": container_id}
