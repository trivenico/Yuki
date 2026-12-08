"""Bounded post-exec monitoring for gate-first Docker containers.

The gate has already exec-replaced itself before this monitor is entered.
Live logs are consumed with a strict aggregate output ceiling while observing
cancellation and the execution deadline. The monitor never starts, execs, or
restarts a workload.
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
    """Monitor one exact daemon container ID and bound its live output."""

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
        cancelled = False
        timed_out = False

        def should_stop() -> bool:
            nonlocal cancelled, timed_out
            if cancellation_check is not None:
                try:
                    cancelled = cancellation_check() is True
                except Exception:
                    cancelled = True
                if cancelled:
                    return True
            if time.monotonic() >= deadline:
                timed_out = True
                return True
            return False

        ceiling = min(self.output_limit_bytes, profile.policy.max_output_bytes)
        try:
            logs = self.docker_client.follow_logs(
                container_id=container.container_id,
                output_limit_bytes=ceiling,
                should_stop=should_stop,
                poll_interval_seconds=self.poll_interval_seconds,
            )
        except ExecutionGateDockerLifecycleError:
            raise
        except Exception as exc:
            raise ExecutionGateDockerLifecycleError(
                "Docker live log monitoring failed"
            ) from exc
        if type(logs) is not tuple or len(logs) != 4:
            raise ExecutionGateDockerLifecycleError("Docker live log monitor returned an invalid result")
        stdout, stderr, output_truncated, stop_reason = logs
        if (
            not isinstance(stdout, bytes)
            or not isinstance(stderr, bytes)
            or type(output_truncated) is not bool
            or len(stdout) + len(stderr) > ceiling
        ):
            raise ExecutionGateDockerLifecycleError("Docker live log monitor exceeded its output contract")
        if stop_reason == "output_limit":
            output_truncated = True
        if stop_reason in ("cancelled", True) and not cancelled and not timed_out:
            # A client-side stop not attributable to the supplied controls is
            # not interpreted as successful task completion.
            raise ExecutionGateDockerLifecycleError("Docker live log stream stopped unexpectedly")
        if cancelled or timed_out or output_truncated:
            self.docker_client.remove(container_id=container.container_id)
            exit_code = -1
        else:
            if time.monotonic() >= deadline:
                timed_out = True
                self.docker_client.remove(container_id=container.container_id)
                exit_code = -1
            else:
                inspected = self.docker_client._run([
                    self.docker_client.docker_binary, "inspect", container.container_id,
                ])
                if getattr(inspected, "returncode", None) != 0:
                    raise ExecutionGateDockerLifecycleError(
                        "Docker could not inspect the monitored gate container"
                    )
                raw = getattr(inspected, "stdout", b"")
                try:
                    if isinstance(raw, bytes):
                        raw = raw.decode("utf-8")
                    payload = json.loads(raw)
                    if (
                        type(payload) is not list or len(payload) != 1
                        or not isinstance(payload[0], dict)
                        or payload[0].get("Id") != container.container_id
                        or not isinstance(payload[0].get("State"), dict)
                    ):
                        raise ValueError("container identity mismatch")
                    state = payload[0]["State"]
                    if (
                        type(state.get("Running")) is not bool
                        or type(state.get("OOMKilled")) is not bool
                    ):
                        raise ValueError("invalid process state")
                    if state["Running"]:
                        raise ValueError("log stream ended while container was running")
                    code = state.get("ExitCode")
                    if type(code) is not int or isinstance(code, bool) or not 0 <= code <= 255:
                        raise ValueError("invalid exit code")
                    if state["OOMKilled"] and code == 0:
                        raise ValueError("OOM-killed process reported success")
                    exit_code = code
                except (UnicodeDecodeError, json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
                    raise ExecutionGateDockerLifecycleError(
                        "Docker returned malformed post-exec process state"
                    ) from exc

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
