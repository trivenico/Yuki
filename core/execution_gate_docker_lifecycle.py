"""Fail-closed Docker lifecycle client for gate-first sandbox containers.

The client accepts only pre-built argv (never shell text), verifies daemon
container identity, and streams logs under a strict byte ceiling.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
import subprocess
import threading
import time
from typing import Callable, Sequence


class ExecutionGateDockerLifecycleError(RuntimeError):
    """Docker lifecycle operation failed or returned unverifiable data."""


@dataclass(frozen=True, slots=True)
class CreatedGateContainer:
    name: str
    container_id: str

    def __post_init__(self) -> None:
        if type(self.name) is not str or not re.fullmatch(r"yuki-[0-9a-f]{32}", self.name):
            raise ValueError("container name is invalid")
        if type(self.container_id) is not str or not re.fullmatch(r"[0-9a-f]{64}", self.container_id):
            raise ValueError("container ID is invalid")


class DockerGateContainerClient:
    """Small lifecycle surface bound to one configured Docker daemon endpoint."""

    def __init__(
        self,
        *,
        docker_binary: str,
        docker_host: str,
        runner: Callable[..., object] | None = None,
        popen: Callable[..., object] | None = None,
        operation_timeout_seconds: float = 15.0,
    ) -> None:
        if type(docker_binary) is not str or not docker_binary.startswith("/"):
            raise ValueError("docker_binary must be an absolute path")
        if type(docker_host) is not str or not docker_host.startswith("unix:///"):
            raise ValueError("docker_host must be a local Unix socket")
        if isinstance(operation_timeout_seconds, bool) or not isinstance(operation_timeout_seconds, (int, float)) or not 0.1 <= operation_timeout_seconds <= 60:
            raise ValueError("operation timeout is invalid")
        self.docker_binary = docker_binary
        self.docker_host = docker_host
        self.runner = runner or subprocess.run
        self.popen = popen or subprocess.Popen
        self.operation_timeout_seconds = float(operation_timeout_seconds)
        # Remember only removals this client observed Docker confirm. The monitor
        # and executor may both enforce cleanup for the same unique container.
        self._removed_names: set[str] = set()
        self._removal_lock = threading.Lock()

    def _run(self, argv: Sequence[str], *, timeout: float | None = None) -> object:
        if type(argv) not in (tuple, list) or not argv:
            raise ExecutionGateDockerLifecycleError("Docker argv is invalid")
        if any(type(part) is not str or not part or "\x00" in part for part in argv):
            raise ExecutionGateDockerLifecycleError("Docker argv contains invalid arguments")
        bounded_timeout = self.operation_timeout_seconds if timeout is None else min(
            self.operation_timeout_seconds, max(0.1, float(timeout))
        )
        try:
            result = self.runner(
                list(argv), capture_output=True, check=False, timeout=bounded_timeout,
                env={"DOCKER_HOST": self.docker_host, "PATH": "/usr/bin:/bin"},
            )
        except subprocess.TimeoutExpired as exc:
            raise ExecutionGateDockerLifecycleError("Docker lifecycle operation timed out") from exc
        except Exception as exc:
            raise ExecutionGateDockerLifecycleError("Docker lifecycle operation failed") from exc
        if type(getattr(result, "returncode", None)) is not int:
            raise ExecutionGateDockerLifecycleError("Docker runner returned an invalid status")
        return result

    def create(self, *, argv: Sequence[str], container_name: str) -> CreatedGateContainer:
        if type(container_name) is not str or not re.fullmatch(r"yuki-[0-9a-f]{32}", container_name):
            raise ExecutionGateDockerLifecycleError("container name is invalid")
        if type(argv) not in (tuple, list) or len(argv) < 4:
            raise ExecutionGateDockerLifecycleError("gate container create argv is invalid")
        if argv[0] != self.docker_binary or argv[1] != "create":
            raise ExecutionGateDockerLifecycleError("gate container create argv does not invoke Docker create")
        try:
            name_index = argv.index("--name")
        except ValueError as exc:
            raise ExecutionGateDockerLifecycleError("gate container create argv omits an explicit name") from exc
        if name_index + 1 >= len(argv) or argv[name_index + 1] != container_name:
            raise ExecutionGateDockerLifecycleError("gate container create argv does not bind the requested identity")
        result = self._run(argv)
        if result.returncode != 0:
            raise ExecutionGateDockerLifecycleError("Docker could not create the gate container")
        raw = getattr(result, "stdout", b"")
        try:
            value = raw.decode("ascii").strip() if isinstance(raw, bytes) else raw.strip()
        except UnicodeDecodeError as exc:
            raise ExecutionGateDockerLifecycleError("Docker returned an invalid container identity") from exc
        if type(value) is not str or not re.fullmatch(r"[0-9a-f]{64}", value):
            raise ExecutionGateDockerLifecycleError("Docker returned an invalid container identity")
        with self._removal_lock:
            self._removed_names.discard(container_name)
        return CreatedGateContainer(container_name, value)

    def start(self, container: CreatedGateContainer) -> None:
        if not isinstance(container, CreatedGateContainer):
            raise TypeError("container must be a CreatedGateContainer")
        result = self._run([self.docker_binary, "start", container.container_id])
        if result.returncode != 0:
            raise ExecutionGateDockerLifecycleError("Docker could not start the gate container")

    def remove(self, *, container_name: str) -> bool:
        if type(container_name) is not str or not re.fullmatch(r"yuki-[0-9a-f]{32}", container_name):
            raise ExecutionGateDockerLifecycleError("container name is invalid")
        with self._removal_lock:
            if container_name in self._removed_names:
                return True
            result = self._run([self.docker_binary, "rm", "-f", container_name])
            if result.returncode == 0:
                self._removed_names.add(container_name)
                return True
        # A failed rm is not proof of absence: it may mean daemon outage,
        # permission failure, or an unresolved container. Never report cleanup
        # success unless Docker explicitly confirms removal.
        inspect = self._run([self.docker_binary, "inspect", container_name])
        if inspect.returncode != 0:
            raise ExecutionGateDockerLifecycleError("Docker could not verify gate container removal")
        raise ExecutionGateDockerLifecycleError("Docker reports the gate container still exists")

    def follow_logs(
        self, *, container_id: str, output_limit_bytes: int,
        should_stop: Callable[[], bool],
    ) -> tuple[bytes, bytes, bool, str | None]:
        if type(container_id) is not str or not re.fullmatch(r"[0-9a-f]{64}", container_id):
            raise ExecutionGateDockerLifecycleError("container ID is invalid")
        if type(output_limit_bytes) is not int or not 1 <= output_limit_bytes <= 65_536:
            raise ExecutionGateDockerLifecycleError("log output limit is invalid")
        if not callable(should_stop):
            raise TypeError("should_stop must be callable")
        argv = [self.docker_binary, "logs", container_id]
        try:
            process = self.popen(
                argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                env={"DOCKER_HOST": self.docker_host, "PATH": "/usr/bin:/bin"},
            )
        except Exception as exc:
            raise ExecutionGateDockerLifecycleError("Docker log stream could not start") from exc
        stdout = bytearray()
        stderr = bytearray()
        reason = None
        deadline = time.monotonic() + self.operation_timeout_seconds
        try:
            # Use nonblocking selectors so output and cancellation are both
            # serviced without unbounded communicate()/capture_output buffers.
            import selectors
            import os
            selector = selectors.DefaultSelector()
            assert process.stdout is not None and process.stderr is not None
            for stream, target in ((process.stdout, stdout), (process.stderr, stderr)):
                os.set_blocking(stream.fileno(), False)
                selector.register(stream, selectors.EVENT_READ, target)
            while selector.get_map():
                if should_stop():
                    reason = "cancelled"
                    break
                if time.monotonic() >= deadline:
                    reason = "timeout"
                    break
                remaining = output_limit_bytes - len(stdout) - len(stderr)
                if remaining <= 0:
                    reason = "output_limit"
                    break
                for key, _ in selector.select(timeout=0.05):
                    try:
                        chunk = os.read(key.fileobj.fileno(), min(4096, remaining + 1))
                    except BlockingIOError:
                        continue
                    if not chunk:
                        selector.unregister(key.fileobj)
                        continue
                    room = output_limit_bytes - len(stdout) - len(stderr)
                    key.data.extend(chunk[:room])
                    if len(chunk) > room or len(stdout) + len(stderr) >= output_limit_bytes:
                        reason = "output_limit"
                        break
                if reason:
                    break
            selector.close()
        finally:
            if reason:
                process.kill()
            try:
                process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=1)
            if process.stdout:
                process.stdout.close()
            if process.stderr:
                process.stderr.close()
        return bytes(stdout), bytes(stderr), reason == "output_limit", reason
