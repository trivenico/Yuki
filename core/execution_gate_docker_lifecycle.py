"""Validated Docker CLI lifecycle for gate-first sandbox containers.

This client deliberately accepts argument vectors only. It never invokes a
shell, follows a mutable container name after creation, or treats an
unverified daemon response as a container identity.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import time
from dataclasses import dataclass
from typing import Callable, Sequence


class ExecutionGateDockerLifecycleError(RuntimeError):
    """Docker lifecycle operation failed or returned untrusted data."""


_CONTAINER_NAME = re.compile(r"yuki-[a-f0-9]{32}\Z")
_CONTAINER_ID = re.compile(r"[a-f0-9]{64}\Z")


@dataclass(frozen=True)
class CreatedGateContainer:
    """Immutable daemon identity returned by a successful create operation."""

    name: str
    container_id: str

    def __post_init__(self) -> None:
        if type(self.name) is not str or not _CONTAINER_NAME.fullmatch(self.name):
            raise ValueError("container name is invalid")
        if type(self.container_id) is not str or not _CONTAINER_ID.fullmatch(self.container_id):
            raise ValueError("container ID is invalid")


class DockerGateContainerClient:
    """Bounded, shell-free Docker CLI adapter for a single local daemon."""

    def __init__(
        self,
        *,
        docker_binary: str,
        docker_host: str,
        runner: Callable[..., object] | None = None,
        command_timeout_seconds: float = 15.0,
    ) -> None:
        if type(docker_binary) is not str or not os.path.isabs(docker_binary):
            raise ValueError("docker_binary must be an absolute path")
        if type(docker_host) is not str or not docker_host.startswith("unix:///"):
            raise ValueError("docker_host must identify an absolute Unix socket")
        socket_path = docker_host.removeprefix("unix://")
        if not os.path.isabs(socket_path) or "\x00" in socket_path:
            raise ValueError("docker_host socket path is invalid")
        if isinstance(command_timeout_seconds, bool) or not isinstance(command_timeout_seconds, (int, float)) or not 0.1 <= command_timeout_seconds <= 60:
            raise ValueError("command_timeout_seconds must be between 0.1 and 60")
        if runner is not None and not callable(runner):
            raise TypeError("runner must be callable")
        self.docker_binary = os.path.realpath(docker_binary)
        self.docker_host = docker_host
        self.command_timeout_seconds = float(command_timeout_seconds)
        self._runner = runner or subprocess.run

    def _run(self, argv: Sequence[str]) -> object:
        if type(argv) not in (tuple, list) or not argv:
            raise TypeError("Docker argv must be a non-empty argument sequence")
        if any(type(part) is not str or not part or "\x00" in part for part in argv):
            raise ValueError("Docker argv contains an invalid argument")
        if argv[0] != self.docker_binary:
            raise ValueError("Docker argv must use the configured executable")
        command = list(argv)
        env = {"PATH": os.path.dirname(self.docker_binary), "DOCKER_HOST": self.docker_host}
        # Keep the injectable runner for deterministic unit tests, but use
        # bounded temporary-file capture for the real subprocess path. PIPE +
        # communicate()/subprocess.run() buffers arbitrary daemon output in RAM.
        if self._runner is not subprocess.run:
            try:
                return self._runner(
                    command,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    check=False,
                    timeout=self.command_timeout_seconds,
                    env=env,
                )
            except subprocess.TimeoutExpired as exc:
                raise ExecutionGateDockerLifecycleError("Docker command exceeded its time limit") from exc
            except OSError as exc:
                raise ExecutionGateDockerLifecycleError("Docker command could not be started") from exc

        try:
            process = subprocess.Popen(
                command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, env=env, bufsize=0,
            )
        except OSError as exc:
            raise ExecutionGateDockerLifecycleError(
                "Docker command could not be started"
            ) from exc

        captured = {"stdout": bytearray(), "stderr": bytearray()}
        capture_lock = threading.Lock()
        output_exceeded = threading.Event()

        def drain(stream: object, key: str) -> None:
            # Drain both pipes concurrently to prevent a full pipe deadlock.
            # Retain at most 65,536 bytes total; excess bytes are discarded.
            while True:
                chunk = stream.read(4096)
                if not chunk:
                    return
                with capture_lock:
                    retained = len(captured["stdout"]) + len(captured["stderr"])
                    remaining = max(0, 65_536 - retained)
                    if len(chunk) > remaining:
                        output_exceeded.set()
                    if remaining:
                        captured[key].extend(chunk[:remaining])

        if process.stdout is None or process.stderr is None:
            process.kill()
            process.wait()
            raise ExecutionGateDockerLifecycleError(
                "Docker command output pipes were not created"
            )
        readers = [
            threading.Thread(target=drain, args=(process.stdout, "stdout"), daemon=True),
            threading.Thread(target=drain, args=(process.stderr, "stderr"), daemon=True),
        ]
        for reader in readers:
            reader.start()

        deadline = time.monotonic() + self.command_timeout_seconds
        timed_out = False
        try:
            while process.poll() is None:
                if output_exceeded.is_set():
                    process.kill()
                    break
                if time.monotonic() >= deadline:
                    timed_out = True
                    process.kill()
                    break
                time.sleep(0.01)
            process.wait()
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            for reader in readers:
                reader.join(timeout=1)
            for stream in (process.stdout, process.stderr):
                if stream is not None:
                    stream.close()

        if any(reader.is_alive() for reader in readers):
            raise ExecutionGateDockerLifecycleError(
                "Docker command output stream did not close"
            )
        if output_exceeded.is_set():
            raise ExecutionGateDockerLifecycleError(
                "Docker returned invalid or oversized output"
            )
        if timed_out:
            raise ExecutionGateDockerLifecycleError(
                "Docker command exceeded its time limit"
            )
        return subprocess.CompletedProcess(
            command, process.returncode,
            bytes(captured["stdout"]), bytes(captured["stderr"]),
        )

    @staticmethod
    def _stdout_bytes(result: object) -> bytes:
        value = getattr(result, "stdout", b"")
        if isinstance(value, str):
            value = value.encode("utf-8", errors="strict")
        if not isinstance(value, bytes) or len(value) > 65_536:
            raise ExecutionGateDockerLifecycleError("Docker returned invalid or oversized output")
        return value

    def create(self, *, argv: Sequence[str], container_name: str) -> CreatedGateContainer:
        if type(container_name) is not str or not _CONTAINER_NAME.fullmatch(container_name):
            raise ValueError("container_name is invalid")
        if type(argv) not in (tuple, list) or len(argv) < 4:
            raise ValueError("container create argv is incomplete")
        if argv[0] != self.docker_binary or argv[1] != "create" or "--name" not in argv:
            raise ValueError("container create argv is not a Docker create command")
        name_index = list(argv).index("--name")
        if name_index + 1 >= len(argv) or argv[name_index + 1] != container_name:
            raise ValueError("container create argv name does not match requested identity")
        result = self._run(argv)
        if getattr(result, "returncode", None) != 0:
            raise ExecutionGateDockerLifecycleError("Docker could not create the gate container")
        raw_id = self._stdout_bytes(result).decode("ascii", errors="strict").strip()
        if not _CONTAINER_ID.fullmatch(raw_id):
            raise ExecutionGateDockerLifecycleError("Docker returned an invalid container ID")
        return CreatedGateContainer(container_name, raw_id)

    def start(self, container: CreatedGateContainer) -> None:
        if not isinstance(container, CreatedGateContainer):
            raise TypeError("container must be a CreatedGateContainer")
        result = self._run([self.docker_binary, "start", container.container_id])
        if getattr(result, "returncode", None) != 0:
            raise ExecutionGateDockerLifecycleError("Docker could not start the created gate container")

    def remove(self, *, container_id: str) -> bool:
        """Remove only the immutable daemon object created for this execution."""
        if type(container_id) is not str or not _CONTAINER_ID.fullmatch(container_id):
            raise ValueError("container_id is invalid")
        result = self._run([self.docker_binary, "rm", "-f", container_id])
        if getattr(result, "returncode", None) == 0:
            return True
        stderr = getattr(result, "stderr", b"")
        if isinstance(stderr, bytes):
            stderr = stderr.decode("utf-8", errors="replace")
        # A missing container is already in the desired terminal state. Do not
        # suppress daemon, permission, or transport failures.
        if type(stderr) is str and "No such container" in stderr:
            return True
        return False

    def inspect_state(self, *, container_id: str) -> dict[str, object]:
        """Return a minimal validated state snapshot for one immutable ID."""
        if type(container_id) is not str or not _CONTAINER_ID.fullmatch(container_id):
            raise ValueError("container_id is invalid")
        result = self._run([
            self.docker_binary, "inspect", "--format",
            "{{.Id}} {{json .State}}", container_id,
        ])
        if getattr(result, "returncode", None) != 0:
            raise ExecutionGateDockerLifecycleError(
                "Docker could not inspect the monitored gate container"
            )
        try:
            raw = self._stdout_bytes(result).decode("utf-8", errors="strict").strip()
            returned_id, separator, state_json = raw.partition(" ")
            if not separator or returned_id != container_id or not state_json:
                raise ValueError("container identity mismatch")
            state = json.loads(state_json)
            if not isinstance(state, dict):
                raise ValueError("invalid process state")
            running = state.get("Running")
            oom_killed = state.get("OOMKilled")
            if type(running) is not bool or type(oom_killed) is not bool:
                raise ValueError("invalid process state")
            exit_code = state.get("ExitCode")
            if not running and (
                type(exit_code) is not int or isinstance(exit_code, bool)
                or not 0 <= exit_code <= 255
            ):
                raise ValueError("invalid exit code")
            if running and exit_code is not None and (
                type(exit_code) is not int or isinstance(exit_code, bool)
                or not 0 <= exit_code <= 255
            ):
                raise ValueError("invalid running process exit code")
            if oom_killed and exit_code == 0:
                raise ValueError("OOM-killed process reported success")
            return {
                "running": running,
                "oom_killed": oom_killed,
                "exit_code": exit_code,
            }
        except (UnicodeDecodeError, ValueError, TypeError, KeyError) as exc:
            raise ExecutionGateDockerLifecycleError(
                "Docker returned malformed post-exec process state"
            ) from exc

    def follow_logs(
        self,
        *,
        container_id: str,
        output_limit_bytes: int,
        should_stop: Callable[[], bool],
        poll_interval_seconds: float = 0.05,
    ) -> tuple[bytes, bytes, bool, str | None]:
        """Read bounded live logs; terminate and reap the log client on stop."""
        if type(container_id) is not str or not _CONTAINER_ID.fullmatch(container_id):
            raise ValueError("container_id is invalid")
        if type(output_limit_bytes) is not int or not 1 <= output_limit_bytes <= 65_536:
            raise ValueError("output_limit_bytes is invalid")
        if not callable(should_stop):
            raise TypeError("should_stop must be callable")
        if isinstance(poll_interval_seconds, bool) or not isinstance(poll_interval_seconds, (int, float)) or not 0.01 <= poll_interval_seconds <= 1:
            raise ValueError("poll_interval_seconds is invalid")
        try:
            process = subprocess.Popen(
                [self.docker_binary, "logs", "--follow", container_id],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env={"PATH": os.path.dirname(self.docker_binary), "DOCKER_HOST": self.docker_host},
                bufsize=0,
            )
        except OSError as exc:
            raise ExecutionGateDockerLifecycleError("Docker log stream could not be started") from exc
        stdout = bytearray()
        stderr = bytearray()
        reason = None
        truncated = False
        selector = None
        try:
            import selectors
            selector = selectors.DefaultSelector()
            if process.stdout is None or process.stderr is None:
                raise ExecutionGateDockerLifecycleError("Docker log stream pipes were not created")
            selector.register(process.stdout, selectors.EVENT_READ, stdout)
            selector.register(process.stderr, selectors.EVENT_READ, stderr)
            while selector.get_map():
                if should_stop():
                    reason = "cancelled"
                    break
                for key, _ in selector.select(timeout=float(poll_interval_seconds)):
                    chunk = os.read(key.fileobj.fileno(), min(4096, output_limit_bytes + 1))
                    if not chunk:
                        selector.unregister(key.fileobj)
                        continue
                    target = key.data
                    remaining = output_limit_bytes - len(stdout) - len(stderr)
                    if len(chunk) > remaining:
                        target.extend(chunk[:max(0, remaining)])
                        truncated = True
                        reason = "output_limit"
                        break
                    target.extend(chunk)
                if truncated:
                    break
            natural_eof = not selector.get_map() and reason is None and not truncated
            if natural_eof:
                try:
                    return_code = process.wait(timeout=self.command_timeout_seconds)
                except subprocess.TimeoutExpired as exc:
                    raise ExecutionGateDockerLifecycleError(
                        "Docker log client did not exit after the stream closed"
                    ) from exc
                if return_code != 0:
                    raise ExecutionGateDockerLifecycleError(
                        "Docker log client reported an unsuccessful stream"
                    )
        finally:
            if selector is not None:
                selector.close()
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=1)
            if process.stdout:
                process.stdout.close()
            if process.stderr:
                process.stderr.close()
        return bytes(stdout), bytes(stderr), truncated, reason
