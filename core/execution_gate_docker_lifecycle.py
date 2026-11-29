"""Fail-closed Docker lifecycle client for gate-first sandbox containers.

The client accepts only pre-built argv (never shell text), verifies daemon
container identity, and streams logs under a strict byte ceiling.
"""
from __future__ import annotations

from dataclasses import dataclass
import os
import re
import selectors
import signal
import subprocess
import threading
import time
from typing import Callable, Sequence


class ExecutionGateDockerLifecycleError(RuntimeError):
    """Docker lifecycle operation failed or returned unverifiable data."""



@dataclass(frozen=True, slots=True)
class GateContainerRuntimeIdentity:
    """Docker-daemon-reported identity for one exact running gate container."""

    container_id: str
    name: str
    host_pid: int
    image: str
    labels: tuple[tuple[str, str], ...]

    def __post_init__(self) -> None:
        if type(self.container_id) is not str or not re.fullmatch(r"[0-9a-f]{64}", self.container_id):
            raise ValueError("runtime container ID is invalid")
        if type(self.name) is not str or not re.fullmatch(r"/yuki-[0-9a-f]{32}", self.name):
            raise ValueError("runtime container name is invalid")
        if type(self.host_pid) is not int or self.host_pid <= 0:
            raise ValueError("runtime host PID is invalid")
        if type(self.image) is not str or not re.fullmatch(
            r".+@sha256:[0-9a-f]{64}", self.image
        ):
            raise ValueError("runtime image must be pinned by a SHA-256 digest")
        if type(self.labels) is not tuple or any(
            type(pair) is not tuple or len(pair) != 2
            or any(
                type(item) is not str or not item or "\x00" in item or len(item) > 4096
                for item in pair
            )
            for pair in self.labels
        ):
            raise ValueError("runtime labels are invalid")
        if len({key for key, _ in self.labels}) != len(self.labels):
            raise ValueError("runtime labels contain duplicate keys")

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
        self.runner = runner
        self.popen = popen or subprocess.Popen
        self.operation_timeout_seconds = float(operation_timeout_seconds)
        # Remember only removals this client observed Docker confirm. The monitor
        # and executor may both enforce cleanup for the same unique container.
        self._removed_ids: set[str] = set()
        self._removal_lock = threading.Lock()

    def _run(self, argv: Sequence[str], *, timeout: float | None = None) -> object:
        """Run one Docker command with a hard combined stdout/stderr ceiling."""
        if type(argv) not in (tuple, list) or not argv:
            raise ExecutionGateDockerLifecycleError("Docker argv is invalid")
        if any(type(part) is not str or not part or "\x00" in part for part in argv):
            raise ExecutionGateDockerLifecycleError("Docker argv contains invalid arguments")
        bounded_timeout = self.operation_timeout_seconds if timeout is None else min(
            self.operation_timeout_seconds, max(0.1, float(timeout))
        )
        env = {"DOCKER_HOST": self.docker_host, "PATH": "/usr/bin:/bin"}
        # The injectable runner is a test seam. Production uses Popen below,
        # where output is drained incrementally and never buffered without cap.
        if self.runner is not None:
            try:
                result = self.runner(
                    list(argv), capture_output=True, check=False, timeout=bounded_timeout,
                    env=env,
                )
            except subprocess.TimeoutExpired as exc:
                raise ExecutionGateDockerLifecycleError("Docker lifecycle operation timed out") from exc
            except Exception as exc:
                raise ExecutionGateDockerLifecycleError("Docker lifecycle operation failed") from exc
            if type(getattr(result, "returncode", None)) is not int:
                raise ExecutionGateDockerLifecycleError("Docker runner returned an invalid status")
            for stream_name in ("stdout", "stderr"):
                stream = getattr(result, stream_name, b"")
                if type(stream) not in (bytes, str):
                    raise ExecutionGateDockerLifecycleError("Docker runner returned invalid output")
                size = len(stream) if type(stream) is bytes else len(stream.encode("utf-8", errors="strict"))
                if size > 262_144:
                    raise ExecutionGateDockerLifecycleError("Docker command output exceeds size limit")
            return result

        process = None
        completed = False
        selector = selectors.DefaultSelector()
        stdout = bytearray()
        stderr = bytearray()
        deadline = time.monotonic() + bounded_timeout
        try:
            process = self.popen(
                list(argv), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, env=env, close_fds=True,
                start_new_session=True,
            )
            if process.stdout is None or process.stderr is None:
                raise ExecutionGateDockerLifecycleError("Docker command pipes are unavailable")
            for stream, target in ((process.stdout, stdout), (process.stderr, stderr)):
                os.set_blocking(stream.fileno(), False)
                selector.register(stream, selectors.EVENT_READ, target)
            while selector.get_map():
                remaining_time = deadline - time.monotonic()
                if remaining_time <= 0:
                    raise ExecutionGateDockerLifecycleError("Docker lifecycle operation timed out")
                for key, _ in selector.select(timeout=min(0.05, remaining_time)):
                    remaining_bytes = 262_144 - len(stdout) - len(stderr)
                    try:
                        chunk = os.read(key.fileobj.fileno(), min(4096, remaining_bytes + 1))
                    except BlockingIOError:
                        continue
                    if not chunk:
                        selector.unregister(key.fileobj)
                        continue
                    if len(chunk) > remaining_bytes:
                        raise ExecutionGateDockerLifecycleError(
                            "Docker command output exceeds size limit"
                        )
                    key.data.extend(chunk)
            returncode = process.wait(timeout=max(0.01, deadline - time.monotonic()))
            completed = True
            return subprocess.CompletedProcess(
                list(argv), returncode, bytes(stdout), bytes(stderr)
            )
        except subprocess.TimeoutExpired as exc:
            raise ExecutionGateDockerLifecycleError("Docker lifecycle operation timed out") from exc
        except ExecutionGateDockerLifecycleError:
            raise
        except Exception as exc:
            raise ExecutionGateDockerLifecycleError("Docker lifecycle operation failed") from exc
        finally:
            selector.close()
            if process is not None:
                if not completed:
                    # Docker CLI descendants must not survive a timeout or
                    # output-limit failure while holding inherited pipe FDs.
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    try:
                        process.wait(timeout=1)
                    except subprocess.TimeoutExpired:
                        pass
                for stream in (process.stdout, process.stderr):
                    if stream is not None:
                        stream.close()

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
            self._removed_ids.discard(value)
        return CreatedGateContainer(container_name, value)

    def start(self, container: CreatedGateContainer) -> None:
        if not isinstance(container, CreatedGateContainer):
            raise TypeError("container must be a CreatedGateContainer")
        result = self._run([self.docker_binary, "start", container.container_id])
        if result.returncode != 0:
            raise ExecutionGateDockerLifecycleError("Docker could not start the gate container")


    def inspect_running_identity(
        self,
        container: CreatedGateContainer,
        *,
        expected_labels: dict[str, str],
        expected_image: str,
    ) -> GateContainerRuntimeIdentity:
        """Resolve an exact container ID to Docker's daemon-reported host PID.

        The response is untrusted input and must match the immutable container
        ID, generated name, image reference, and expected run labels. This is
        runtime-record correlation, not kernel attestation.
        """
        if not isinstance(container, CreatedGateContainer):
            raise TypeError("container must be a CreatedGateContainer")
        if type(expected_labels) is not dict or any(
            type(key) is not str or not key or type(value) is not str or not value
            for key, value in expected_labels.items()
        ):
            raise ValueError("expected container labels are invalid")
        if type(expected_image) is not str or not re.fullmatch(
            r".+@sha256:[0-9a-f]{64}", expected_image
        ):
            raise ValueError("expected image must be pinned by a SHA-256 digest")
        inspect_template = (
            '{"Id":{{json .Id}},"Name":{{json .Name}},'
            '"State":{"Running":{{json .State.Running}},"Pid":{{json .State.Pid}}},'
            '"Config":{"Image":{{json .Config.Image}},"Labels":{{json .Config.Labels}}}}'
        )
        result = self._run([
            self.docker_binary, "inspect", "--format", inspect_template, container.container_id,
        ])
        if result.returncode != 0:
            raise ExecutionGateDockerLifecycleError("Docker could not inspect the gate container")
        raw = getattr(result, "stdout", b"")
        if type(raw) is bytes:
            if len(raw) > 262_144:
                raise ExecutionGateDockerLifecycleError("Docker inspect response exceeds size limit")
            try:
                raw = raw.decode("utf-8", errors="strict")
            except UnicodeDecodeError as exc:
                raise ExecutionGateDockerLifecycleError("Docker inspect response is not UTF-8") from exc
        if type(raw) is not str:
            raise ExecutionGateDockerLifecycleError("Docker inspect response is invalid or oversized")
        try:
            if len(raw.encode("utf-8", errors="strict")) > 262_144:
                raise ExecutionGateDockerLifecycleError("Docker inspect response exceeds size limit")
        except UnicodeEncodeError as exc:
            raise ExecutionGateDockerLifecycleError("Docker inspect response contains invalid Unicode") from exc
        import json
        def reject_duplicate_keys(pairs):
            result = {}
            for key, item in pairs:
                if key in result:
                    raise ValueError("duplicate JSON object key")
                result[key] = item
            return result
        try:
            value = json.loads(raw, object_pairs_hook=reject_duplicate_keys)
        except (ValueError, TypeError) as exc:
            raise ExecutionGateDockerLifecycleError("Docker inspect response is malformed") from exc
        if type(value) is not dict:
            raise ExecutionGateDockerLifecycleError("Docker inspect response has an invalid shape")
        state = value.get("State")
        config = value.get("Config")
        labels = config.get("Labels") if type(config) is dict else None
        name = value.get("Name")
        pid = state.get("Pid") if type(state) is dict else None
        if (
            value.get("Id") != container.container_id
            or name != "/" + container.name
            or type(state) is not dict or state.get("Running") is not True
            or type(pid) is not int or pid <= 0
            or type(config) is not dict or config.get("Image") != expected_image
            or type(labels) is not dict
            or any(
                type(key) is not str or not key or "\x00" in key or len(key) > 256
                or type(value) is not str or "\x00" in value or len(value) > 4096
                for key, value in labels.items()
            )
            or any(labels.get(key) != expected for key, expected in expected_labels.items())
        ):
            raise ExecutionGateDockerLifecycleError("Docker inspect identity does not match the authorized gate run")
        try:
            return GateContainerRuntimeIdentity(
                container_id=container.container_id,
                name=name,
                host_pid=pid,
                image=expected_image,
                labels=tuple(sorted(labels.items())),
            )
        except (TypeError, ValueError) as exc:
            raise ExecutionGateDockerLifecycleError("Docker inspect labels are invalid") from exc

    def remove(self, *, container: CreatedGateContainer) -> bool:
        """Remove and verify absence of the exact immutable container ID."""
        if not isinstance(container, CreatedGateContainer):
            raise TypeError("container must be a CreatedGateContainer")
        container_id = container.container_id
        with self._removal_lock:
            if container_id in self._removed_ids:
                return True
            result = self._run([self.docker_binary, "rm", "-f", container_id])
            # Even a successful rm exit is not the absence proof: verify via
            # a separate successful daemon listing keyed by the full ID.
            # Query all containers by the immutable full ID; a successful
            # empty result is the only accepted absence proof. A daemon error
            # or any matching output remains a hard fail. The rm exit status
            # is intentionally not treated as proof of absence.
            inspect = self._run([
                self.docker_binary, "ps", "-a", "--no-trunc",
                "--filter", "id=" + container_id, "--format", "{{.ID}}",
            ])
            if inspect.returncode != 0:
                raise ExecutionGateDockerLifecycleError(
                    "Docker could not verify gate container removal"
                )
            raw = getattr(inspect, "stdout", b"")
            if type(raw) is bytes:
                try:
                    raw = raw.decode("ascii", errors="strict")
                except UnicodeDecodeError as exc:
                    raise ExecutionGateDockerLifecycleError(
                        "Docker returned invalid container-list identity"
                    ) from exc
            if type(raw) is not str or raw.strip():
                raise ExecutionGateDockerLifecycleError(
                    "Docker reports the gate container still exists"
                )
            self._removed_ids.add(container_id)
            return True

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
