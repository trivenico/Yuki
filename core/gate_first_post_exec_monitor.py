"""Bounded post-exec monitoring for gate-first Docker containers.

The gate has already exec-replaced itself before this monitor is entered.
Monitoring uses Docker inspect polling and bounded post-exit log retrieval;
it never starts, execs, or restarts a workload.
"""
from __future__ import annotations

import json
import time
from typing import Callable

from core.execution_gate_docker_lifecycle import (
    CreatedGateContainer,
    DockerGateContainerClient,
    ExecutionGateDockerLifecycleError,
)
from core.sandbox_executor import SandboxExecutionProfile, SandboxExecutionResult


class DockerGatePostExecMonitor:
    """Poll one exact daemon container ID, then retrieve bounded task logs."""

    def __init__(
        self,
        *,
        docker_client: DockerGateContainerClient,
        poll_interval_seconds: float = 0.1,
        output_limit_bytes: int = 65_536,
    ) -> None:
        if not isinstance(docker_client, DockerGateContainerClient):
            raise TypeError("docker_client must be a DockerGateContainerClient")
        if isinstance(poll_interval_seconds, bool) or not isinstance(poll_interval_seconds, (int, float)) or not 0.02 <= poll_interval_seconds <= 1:
            raise ValueError("poll_interval_seconds must be between 0.02 and 1")
        if type(output_limit_bytes) is not int or not 1 <= output_limit_bytes <= 65_536:
            raise ValueError("output_limit_bytes must be between 1 and 65536")
        self.docker_client = docker_client
        self.poll_interval_seconds = float(poll_interval_seconds)
        self.output_limit_bytes = output_limit_bytes

    def __call__(
        self,
        *,
        container: CreatedGateContainer,
        snapshot: object,
        task: object,
        execution_spec: object,
        profile: SandboxExecutionProfile,
        started_at: float,
        cancellation_check: Callable[[], bool] | None = None,
    ) -> SandboxExecutionResult:
        if (
            not isinstance(container, CreatedGateContainer)
            or type(container.container_id) is not str
            or len(container.container_id) != 64
            or not isinstance(profile, SandboxExecutionProfile)
        ):
            raise ValueError("monitor requires the exact created container and immutable profile")
        deadline = started_at + profile.policy.timeout_seconds
        timed_out = False
        cancelled = False
        exit_code = -1
        while True:
            if cancellation_check is not None:
                try:
                    cancelled = cancellation_check() is True
                except Exception:
                    cancelled = True
                if cancelled:
                    self.docker_client.remove_container(container_id=container.container_id)
                    break
            if time.monotonic() >= deadline:
                timed_out = True
                self.docker_client.remove_container(container_id=container.container_id)
                break
            result = self.docker_client._run([
                self.docker_client.docker_binary, "inspect", container.container_id,
            ])
            if getattr(result, "returncode", None) != 0:
                raise ExecutionGateDockerLifecycleError(
                    "Docker could not inspect the monitored gate container"
                )
            raw = getattr(result, "stdout", b"")
            try:
                payload = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw)
                state = payload[0]["State"]
                if (
                    type(payload) is not list or len(payload) != 1
                    or payload[0].get("Id") != container.container_id
                    or not isinstance(state, dict)
                    or type(state.get("Running")) is not bool
                    or type(state.get("OOMKilled")) is not bool
                ):
                    raise ValueError("invalid inspect response")
            except (UnicodeDecodeError, json.JSONDecodeError, KeyError, IndexError, TypeError, ValueError) as exc:
                raise ExecutionGateDockerLifecycleError(
                    "Docker returned malformed post-exec process state"
                ) from exc
            if state["Running"] is False:
                code = state.get("ExitCode")
                if type(code) is not int or isinstance(code, bool) or not 0 <= code <= 255:
                    raise ExecutionGateDockerLifecycleError("Docker returned an invalid task exit code")
                if state.get("OOMKilled") is True and code == 0:
                    raise ExecutionGateDockerLifecycleError(
                        "Docker reported an OOM-killed task with a successful exit code"
                    )
                exit_code = code
                break
            time.sleep(self.poll_interval_seconds)

        stdout = b""
        stderr = b""
        output_truncated = False
        if not timed_out and not cancelled:
            ceiling = min(self.output_limit_bytes, profile.policy.max_output_bytes)

            def stop_reason() -> str | None:
                if cancellation_check is not None:
                    try:
                        if cancellation_check() is True:
                            return "cancelled"
                    except Exception:
                        return "cancelled"
                if time.monotonic() >= deadline:
                    return "timeout"
                return None

            remaining = max(0.1, min(3600.0, deadline - time.monotonic()))
            try:
                stdout, stderr, output_truncated, stop = self.docker_client.follow_logs(
                    container_id=container.container_id,
                    should_stop=stop_reason,
                    timeout_seconds=remaining,
                    output_limit_bytes=ceiling,
                )
            except ExecutionGateDockerLifecycleError:
                raise
            except Exception as exc:
                raise ExecutionGateDockerLifecycleError(
                    "Docker could not follow bounded completed task logs"
                ) from exc
            if not isinstance(stdout, bytes) or not isinstance(stderr, bytes) or type(output_truncated) is not bool:
                raise ExecutionGateDockerLifecycleError("Docker live log follower returned invalid output")
            if stop not in {None, "cancelled", "timeout", "output_limit"}:
                raise ExecutionGateDockerLifecycleError("Docker live log follower returned an invalid stop reason")
            cancelled = stop == "cancelled"
            timed_out = stop == "timeout"
            output_truncated = output_truncated or stop == "output_limit"
            if stop is not None:
                # The workload has already exited, but stop conditions still
                # require explicit daemon-side cleanup and absence verification.
                self.docker_client.remove_container(container_id=container.container_id)
        return SandboxExecutionResult(
            exit_code=exit_code,
            stdout=stdout,
            stderr=stderr,
            duration_seconds=max(0.0, time.monotonic() - started_at),
            timed_out=timed_out,
            output_truncated=output_truncated,
            container_id=container.container_id,
            cancelled=cancelled,
        )