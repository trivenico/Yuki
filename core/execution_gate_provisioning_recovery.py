"""Fail-closed recovery orchestration for pre-authorization Docker reservations."""
from __future__ import annotations

import re
from typing import Any, Callable

from core.execution_gate_docker_lifecycle import (
    DockerGateContainerNotFound, DockerGateContainerClient,
    ExecutionGateDockerLifecycleError,
)


class ProvisioningRecoveryError(RuntimeError):
    """A provisioning reservation could not be safely reconciled."""


_CONTAINER_ID = re.compile(r"^[0-9a-f]{64}$")


def recover_provisioning_reservation(
    *, store: Any, docker: DockerGateContainerClient, reservation_id: str,
    verify_identity: Callable[[dict[str, object], dict[str, Any]], bool],
    actor: str = "trusted-execution-supervisor",
) -> dict[str, object]:
    """Reconcile one reservation without ever selecting by container name.

    `verify_identity` must be a trusted supervisor-owned verifier. It receives
    the persisted reservation and daemon-inspected container result and must
    validate the complete immutable create contract before returning True.
    This coordinator is not safe when wired to an ad-hoc caller predicate.
    """
    if type(reservation_id) is not str or not re.fullmatch(r"[0-9a-f]{64}", reservation_id):
        raise ValueError("reservation_id must be a 64-character lowercase hex token")
    if not callable(verify_identity):
        raise TypeError("a trusted complete-identity verifier is required")
    reservation = store.get_execution_provisioning_reservation(reservation_id)
    if reservation is None:
        raise ProvisioningRecoveryError("provisioning reservation does not exist")
    if reservation["state"] not in {"provisioning", "reconciliation_required"}:
        raise ProvisioningRecoveryError("reservation is not unresolved")

    def unresolved(reason: str, *, container_id: str | None = None) -> dict[str, object]:
        if reservation["state"] == "provisioning":
            store.mark_execution_provisioning_reconciliation_required(
                reservation_id, failure_code=reason, actor=actor,
            )
            reservation["state"] = "reconciliation_required"
        result: dict[str, object] = {
            "reservation_id": reservation_id, "state": "reconciliation_required",
            "reason": reason,
        }
        if container_id is not None:
            result["container_id"] = container_id
        return result

    def lookup() -> list[str] | None:
        try:
            matches = docker.find_containers_by_reservation(reservation_id=reservation_id)
        except ExecutionGateDockerLifecycleError:
            return None
        if (
            type(matches) is not list or len(matches) > 128
            or any(type(value) is not str or not _CONTAINER_ID.fullmatch(value) for value in matches)
            or len(set(matches)) != len(matches)
        ):
            return None
        return matches

    matches = lookup()
    if matches is None:
        return unresolved("label_lookup_unavailable")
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
        return unresolved("multiple_label_matches")

    container_id = matches[0]
    try:
        inspected = docker.inspect_reservation_container(
            container_id=container_id, reservation_id=reservation_id,
        )
        if inspected.get("name") != "/" + reservation["container_name"]:
            return unresolved("reserved_name_mismatch", container_id=container_id)
        # A provisioning reservation is created before gate release. Recovery
        # may only destroy the still-waiting, never-started gate container.
        # A running/restarted/previously-exited container is an incident, not
        # an ordinary provisioning orphan, and must not be auto-removed here.
        if (
            inspected.get("running") is not False
            or inspected.get("status") != "created"
            or inspected.get("restart_count") != 0
            or inspected.get("daemon_inspect", {}).get("State", {}).get("Pid") != 0
        ):
            return unresolved("container_not_in_waiting_state", container_id=container_id)
        if verify_identity(reservation, inspected) is not True:
            return unresolved("container_identity_unverified", container_id=container_id)
    except DockerGateContainerNotFound:
        # The listed container disappeared between list and inspect. A fresh
        # exact-label lookup is required before recording absence.
        fresh = lookup()
        if fresh == []:
            if reservation["state"] == "provisioning":
                store.mark_execution_provisioning_reconciliation_required(
                    reservation_id, failure_code="container_disappeared", actor=actor,
                )
            result = store.finalize_absent_execution_provisioning_reservation(
                reservation_id,
                evidence={"label_lookup_completed": True, "match_count": 0,
                          "daemon_absent": True, "lookup_method": "exact_reservation_label"},
                actor=actor,
            )
            return {"reservation_id": reservation_id, "state": "terminal",
                    "task_state": result["task_state"], "reason": "confirmed_absent"}
        return unresolved("container_disappearance_unconfirmed", container_id=container_id)
    except (ExecutionGateDockerLifecycleError, Exception):
        return unresolved("container_identity_unverified", container_id=container_id)

    try:
        removed = docker.remove_container(container_id=container_id)
        if removed is not True:
            return unresolved("exact_id_cleanup_unverified", container_id=container_id)
    except ExecutionGateDockerLifecycleError:
        return unresolved("exact_id_cleanup_unverified", container_id=container_id)

    # A second label scan closes the gap where another matching container
    # appeared after the first scan. Exact-ID removal alone is not enough to
    # prove that this reservation has no remaining daemon objects.
    remaining = lookup()
    if remaining != []:
        return unresolved("post_cleanup_label_lookup_unverified", container_id=container_id)

    result = store.finalize_absent_execution_provisioning_reservation(
        reservation_id,
        evidence={"label_lookup_completed": True, "match_count": 1,
                  "daemon_absent": True, "cleanup_method": "exact_container_id",
                  "cleanup_verified": True, "container_id": container_id,
                  "lookup_method": "exact_reservation_label",
                  "post_cleanup_match_count": 0},
        actor=actor,
    )
    return {"reservation_id": reservation_id, "state": "terminal",
            "task_state": result["task_state"], "reason": "exact_id_removed",
            "container_id": container_id}
