"""Approval-gated, bounded execution for coding tasks in Docker sandboxes.

This runner never invokes a host shell. It delegates isolation flags to
core.sandbox_runtime and refuses to start unless a trusted approval callback
returns exactly True. The caller wires that callback to Yuki's authenticated,
actor/session-bound approval coordinator.
"""
from __future__ import annotations

from dataclasses import dataclass
import os
import secrets
import stat
import subprocess
import threading
import time
from typing import Callable, Sequence
from urllib.parse import urlsplit

from core.sandbox_policy import SandboxPolicy, SandboxPolicyError
from core.sandbox_runtime import SandboxRuntimeError, build_docker_argv


_DOCKER_CLI = "/usr/bin/docker"


class SandboxExecutionError(RuntimeError):
    """Execution was refused or the sandbox runtime could not be started."""


@dataclass(frozen=True)
class SandboxExecutionRequest:
    """Exact execution intent the trusted approval system must authorize."""

    image: str
    workspace: str
    command: tuple[str, ...]
    timeout_seconds: int
    memory_mb: int
    cpu_millis: int
    max_output_bytes: int
    capabilities: frozenset[str]


@dataclass(frozen=True)
class SandboxExecutionResult:
    returncode: int
    output: str
    timed_out: bool
    output_truncated: bool
    duration_seconds: float


def _validate_docker_cli() -> None:
    """Require a trusted path to the pinned, root-owned Docker CLI binary."""
    try:
        info = os.lstat(_DOCKER_CLI)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != 0
            or info.st_mode & 0o022
            or not info.st_mode & 0o111
        ):
            raise SandboxExecutionError("pinned Docker CLI failed host ownership or permission checks")

        # Every ancestor must be a real, root-owned directory that an
        # unprivileged process cannot replace by writing to the directory.
        parent = os.path.dirname(_DOCKER_CLI)
        while True:
            directory = os.lstat(parent)
            if (
                not stat.S_ISDIR(directory.st_mode)
                or directory.st_uid != 0
                or directory.st_mode & 0o022
            ):
                raise SandboxExecutionError(
                    "pinned Docker CLI parent failed host ownership or permission checks"
                )
            if parent == os.path.dirname(parent):
                break
            parent = os.path.dirname(parent)
    except OSError as exc:
        raise SandboxExecutionError("pinned Docker CLI or parent is unavailable") from exc


def _validate_docker_socket(path: str, *, expected_uid: int) -> None:
    """Reject missing, substituted, or unexpectedly exposed Docker sockets."""
    try:
        info = os.lstat(path)
        parent = os.stat(os.path.realpath(os.path.dirname(path)))
    except OSError as exc:
        raise SandboxExecutionError("approved Docker socket or parent is unavailable") from exc
    parent_is_private = (
        parent.st_uid == expected_uid
        and not parent.st_mode & 0o077
    ) if expected_uid != 0 else (
        parent.st_uid == 0
        and not parent.st_mode & 0o022
    )
    if (
        not stat.S_ISSOCK(info.st_mode)
        or info.st_uid != expected_uid
        or info.st_mode & 0o007
        or (expected_uid != 0 and info.st_mode & 0o070)
        or not stat.S_ISDIR(parent.st_mode)
        or not parent_is_private
    ):
        raise SandboxExecutionError("Docker socket failed type, ownership, or permission checks")


def _docker_host_argument() -> str:
    """Accept only an approved local Unix socket with expected host metadata."""
    configured = os.environ.get("DOCKER_HOST", "unix:///var/run/docker.sock")
    try:
        parsed = urlsplit(configured)
    except ValueError as exc:
        raise SandboxExecutionError("Docker must use a local Unix socket") from exc
    if (
        parsed.scheme != "unix" or parsed.netloc or not parsed.path.startswith("/")
        or parsed.query or parsed.fragment or chr(0) in parsed.path
    ):
        raise SandboxExecutionError("remote Docker endpoints are not supported for workspace bind mounts")
    allowed_paths = {"/var/run/docker.sock": 0}
    if hasattr(os, "getuid"):
        allowed_paths[f"/run/user/{os.getuid()}/docker.sock"] = os.getuid()
    if parsed.path not in allowed_paths:
        raise SandboxExecutionError("Docker socket path is not an approved local endpoint")
    _validate_docker_socket(parsed.path, expected_uid=allowed_paths[parsed.path])
    return "unix://" + parsed.path


def _docker_environment() -> dict[str, str]:
    """Pass only OS basics; Docker endpoint selection is pinned via --host."""
    allowed = {"PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "HOME", "USERPROFILE"}
    return {key: value for key, value in os.environ.items() if key in allowed}


def _kill_container(container_name: str, docker_host: str | None = None) -> bool:
    """Return whether Docker confirmed removal of the named container."""
    try:
        completed = subprocess.run(
            [_DOCKER_CLI, "--host", docker_host or _docker_host_argument(), "rm", "--force", container_name],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            shell=False,
            env=_docker_environment(),
            timeout=5,
            check=False,
        )
        return completed.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def run_sandboxed_task(
    policy: SandboxPolicy,
    *,
    image: str,
    workspace: str,
    command: Sequence[str],
    approve: Callable[[SandboxExecutionRequest], bool],
) -> SandboxExecutionResult:
    """Run one approved command in a restrictive Docker container.

    The approval callback must adapt Yuki's trusted coordinator, not a
    model-generated boolean or a skill-controlled flag. It receives the exact
    image, resolved workspace, argv command, resource bounds, and immutable
    capability set. The coordinator must present and compare every field,
    especially read_workspace versus write_workspace, before authorizing.
    A callback that ignores capabilities is not a valid security adapter.
    Approval is required for every invocation. Commands are argv arrays
    (never shell strings); output is capped.
    """
    if not callable(approve):
        raise SandboxExecutionError("a trusted per-run approval callback is required")
    if (
        not isinstance(command, (list, tuple))
        or not command
        or len(command) > 64
        or any(not isinstance(arg, str) or not arg or "\x00" in arg or len(arg) > 2048 for arg in command)
        or sum(len(arg) for arg in command) > 8192
    ):
        raise SandboxExecutionError("command argv exceeds the configured count or size limits")
    try:
        policy.validate()
        argv = build_docker_argv(
            policy, image=image, workspace=workspace, command=command
        )
    except (SandboxPolicyError, SandboxRuntimeError, TypeError, ValueError) as exc:
        raise SandboxExecutionError("sandbox request rejected by policy") from exc

    # Resolve daemon selection before approval and reuse it for launch/cleanup.
    docker_host = _docker_host_argument()
    _validate_docker_cli()
    request = SandboxExecutionRequest(
        image=image,
        workspace=os.path.realpath(workspace),
        command=tuple(command),
        timeout_seconds=policy.timeout_seconds,
        memory_mb=policy.memory_mb,
        cpu_millis=policy.cpu_millis,
        max_output_bytes=policy.max_output_bytes,
        capabilities=policy.capabilities,
    )
    try:
        approved = approve(request)
    except Exception as exc:
        raise SandboxExecutionError("approval failed; execution denied") from exc
    if approved is not True:
        raise SandboxExecutionError("execution requires explicit approval")

    container_name = "yuki-task-" + secrets.token_hex(12)
    # Pin both executable and daemon: never resolve a CLI from inherited PATH.
    argv[0] = _DOCKER_CLI
    argv[1:1] = ["--host", docker_host]
    # The runner owns cleanup; disable Docker's --rm so it can confirm removal.
    if "--rm" in argv:
        argv.remove("--rm")
    image_index = len(argv) - len(command) - 1
    argv[image_index:image_index] = ["--name", container_name]

    output = bytearray()
    output_truncated = threading.Event()
    reader_errors: list[BaseException] = []
    started = time.monotonic()
    try:
        process = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            shell=False,
            close_fds=True,
            env=_docker_environment(),
        )
    except OSError as exc:
        raise SandboxExecutionError("could not start Docker sandbox runtime") from exc

    def drain_output() -> None:
        try:
            stream = process.stdout
            if stream is None:
                return
            limit = policy.max_output_bytes
            while True:
                chunk = stream.read(min(8192, limit + 1))
                if not chunk:
                    break
                remaining = limit - len(output)
                if len(chunk) > remaining:
                    if remaining > 0:
                        output.extend(chunk[:remaining])
                    output_truncated.set()
                    try:
                        process.kill()
                    except OSError:
                        pass
                    break
                output.extend(chunk)
                if len(output) >= limit:
                    extra = stream.read(1)
                    if extra:
                        output_truncated.set()
                        try:
                            process.kill()
                        except OSError:
                            pass
                    break
        except BaseException as exc:
            reader_errors.append(exc)

    reader = threading.Thread(target=drain_output, name="yuki-sandbox-output", daemon=True)
    reader.start()
    timed_out = False
    try:
        returncode = process.wait(timeout=policy.timeout_seconds)
    except subprocess.TimeoutExpired:
        timed_out = True
        try:
            process.kill()
        except OSError:
            pass
        try:
            returncode = process.wait(timeout=5)
        except subprocess.TimeoutExpired as exc:
            raise SandboxExecutionError("sandbox runtime did not stop after timeout") from exc
    finally:
        reader.join(timeout=2)
        if reader.is_alive() and process.stdout is not None:
            try:
                process.stdout.close()
            except OSError:
                pass
            reader.join(timeout=1)
        # Cleanup must be confirmed; a failed cleanup must never look successful.
        # docker rm --force also stops a container if its CLI was interrupted.
        if not _kill_container(container_name, docker_host):
            raise SandboxExecutionError("sandbox container cleanup could not be confirmed")
    if reader_errors:
        raise SandboxExecutionError("failed while collecting bounded sandbox output") from reader_errors[0]

    return SandboxExecutionResult(
        returncode=int(returncode),
        output=bytes(output).decode("utf-8", errors="replace"),
        timed_out=timed_out,
        output_truncated=output_truncated.is_set(),
        duration_seconds=max(0.0, time.monotonic() - started),
    )
