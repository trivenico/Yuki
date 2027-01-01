"""Lease-fenced bridge from durable tasks to the approved-skill runtime.

This worker validates the fixed skill.invoke task contract and fences every
journal mutation with its exact claim generation. It still invokes the skill
in-process: lease fencing is not process isolation or side-effect cancellation.
Keep general autonomous/untrusted skill execution disabled until the separately
supervised gate-first sandbox lifecycle is integrated.
"""
from __future__ import annotations

from typing import Any
import math
import threading


class _LeaseHeartbeatError(RuntimeError):
    """Lease renewal failed; execution outcome must remain operator-reconciled."""


class DurableSkillWorker:
    def __init__(
        self,
        engine: Any,
        runtime: Any,
        *,
        worker_id: str,
        lease_seconds: int = 60,
        heartbeat_interval_seconds: float = 20,
    ):
        if not isinstance(worker_id, str) or not worker_id or len(worker_id) > 256:
            raise ValueError("worker_id must be non-empty bounded text")
        if isinstance(lease_seconds, bool) or not isinstance(lease_seconds, int) or not 2 <= lease_seconds <= 3600:
            raise ValueError("lease_seconds must be an integer from 2 to 3600")
        if (
            isinstance(heartbeat_interval_seconds, bool)
            or not isinstance(heartbeat_interval_seconds, (int, float))
            or not math.isfinite(heartbeat_interval_seconds)
            or heartbeat_interval_seconds <= 0
            or heartbeat_interval_seconds > min(lease_seconds / 2, 300)
        ):
            raise ValueError("heartbeat interval must be finite, positive, and no greater than half the lease or 300 seconds")
        self.engine = engine
        self.runtime = runtime
        self.worker_id = worker_id
        self.lease_seconds = lease_seconds
        self.heartbeat_interval_seconds = float(heartbeat_interval_seconds)

    def _invoke_with_lease_heartbeat(self, task_id: str, skill_name: str, argument: str, lease_generation: int):
        stop = threading.Event()
        heartbeat_errors: list[Exception] = []

        def renew_lease():
            while not stop.wait(self.heartbeat_interval_seconds):
                try:
                    self.engine.heartbeat(
                        task_id,
                        self.worker_id,
                        lease_generation=lease_generation,
                        lease_seconds=self.lease_seconds,
                    )
                except Exception as error:
                    heartbeat_errors.append(error)
                    stop.set()
                    return

        heartbeat_thread = threading.Thread(
            target=renew_lease,
            name=f"yuki-lease-{task_id[:8]}",
            daemon=True,
        )
        heartbeat_thread.start()
        invocation_error: BaseException | None = None
        result = None
        try:
            result = self.runtime.invoke(skill_name, argument)
        except BaseException as error:
            # Defer propagating invocation errors until the heartbeat thread is
            # joined and its lease status is known. A simultaneous lease loss
            # takes precedence: the invocation outcome is then unreconciled.
            invocation_error = error
        finally:
            stop.set()
            heartbeat_thread.join(timeout=max(1.0, self.heartbeat_interval_seconds + 0.5))
        if heartbeat_thread.is_alive():
            # A heartbeat call that cannot be joined leaves lease ownership
            # uncertain even if no exception has arrived yet. Never publish a
            # successful invocation while the renewal outcome is unresolved.
            raise _LeaseHeartbeatError("task lease heartbeat did not stop cleanly")
        if heartbeat_errors:
            raise _LeaseHeartbeatError("task lease heartbeat failed") from heartbeat_errors[0]
        if invocation_error is not None:
            raise invocation_error
        return result

    def run_once(self) -> dict[str, Any]:
        task = self.engine.claim(self.worker_id, lease_seconds=self.lease_seconds)
        if task is None:
            return {"state": "idle", "status": "no_task"}

        task_id = task["id"]
        lease_generation = task.get("lease_generation")
        if (not isinstance(lease_generation, int)
                or isinstance(lease_generation, bool) or lease_generation < 1):
            # A claim without its fencing token is not safe to execute or publish.
            return {"task_id": task_id, "state": "unknown", "status": "missing_lease_generation"}
        # Side-effecting skill calls must not be automatically retried after an
        # ambiguous failure. Require the submitter to set max_attempts=1.
        if task.get("task_type") != "skill.invoke":
            rejected = self.engine.reject(
                task_id, self.worker_id, "unsupported_task_type",
                lease_generation=lease_generation
            )
            return {
                "task_id": task_id,
                "state": rejected["state"],
                "status": "unsupported_task",
            }
        if task.get("max_attempts") != 1:
            rejected = self.engine.reject(
                task_id, self.worker_id, "unsafe_retry_policy",
                lease_generation=lease_generation
            )
            return {
                "task_id": task_id,
                "state": rejected["state"],
                "status": "unsafe_retry_policy",
            }

        payload = task.get("payload")
        if (
            not isinstance(payload, dict)
            or set(payload) != {"skill_name", "argument"}
            or not isinstance(payload.get("skill_name"), str)
            or not payload["skill_name"]
            or len(payload["skill_name"]) > 128
            or not isinstance(payload.get("argument"), str)
            or len(payload["argument"]) > 20000
        ):
            rejected = self.engine.reject(
                task_id, self.worker_id, "invalid_payload",
                lease_generation=lease_generation
            )
            return {
                "task_id": task_id,
                "state": rejected["state"],
                "status": "invalid_payload",
            }

        skill_name = payload["skill_name"]
        argument = payload["argument"]
        try:
            result = self._invoke_with_lease_heartbeat(
                task_id, skill_name, argument, lease_generation
            )
            if result.ok:
                # Persist only status metadata, never skill output which may
                # contain private data or credentials.
                completed = self.engine.complete(
                    task_id,
                    self.worker_id,
                    {
                        "ok": True,
                        "status": result.status,
                        "skill_name": skill_name,
                    },
                    lease_generation=lease_generation,
                )
                return {
                    "task_id": task_id,
                    "state": completed["state"],
                    "status": result.status,
                    "message": result.message,
                }

            failed = self.engine.fail(
                task_id,
                self.worker_id,
                result.status or "skill invocation failed",
                lease_generation=lease_generation,
                retry_delay_seconds=0,
            )
            return {
                "task_id": task_id,
                "state": failed["state"],
                "status": result.status,
                "message": result.message,
            }
        except Exception as error:
            # A failed heartbeat means this worker can no longer prove it owns
            # the live lease. The skill invocation is in-process and may have
            # continued after lease loss, so do not mutate task state using a
            # potentially stale claim or label the outcome as an ordinary
            # failure. Leave reconciliation to the lease supervisor/operator.
            if isinstance(error, _LeaseHeartbeatError):
                return {
                    "task_id": task_id,
                    "state": "unknown",
                    "status": "lease_lost_outcome_unknown",
                    "message": "Lease renewal failed during an in-process invocation; execution may have continued. Do not replay until reconciled.",
                }
            # If a provider/skill or persistence operation fails after a side
            # effect may have occurred, cancel only if the durable task is still
            # running. If commit succeeded but its response failed, report the
            # persisted terminal state rather than inventing a cancellation.
            persisted_state = "unknown"
            try:
                current = self.engine.get_task(task_id)
                persisted_state = current.get("state", "unknown")
                if persisted_state == "running":
                    # This worker accepts only max_attempts=1, so record a
                    # terminal failure without permitting an automatic replay.
                    current = self.engine.fail(
                        task_id,
                        self.worker_id,
                        "worker invocation raised an exception",
                        lease_generation=lease_generation,
                        retry_delay_seconds=0,
                    )
                    persisted_state = current.get("state", "failed")
            except Exception:
                pass
            return {
                "task_id": task_id,
                "state": persisted_state,
                "status": "worker_error",
                "message": "Worker encountered an error; inspect durable state and audit events before resubmitting.",
            }
