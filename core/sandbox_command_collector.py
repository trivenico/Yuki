"""Bounded POSIX subprocess collection for trusted host runtime probes.

The collector never invokes a shell. Output limits are enforced while reading,
and timeout/overflow terminates the entire process group. This is not a
sandbox and does not authenticate the executable or its daemon peer.
"""
from __future__ import annotations

from dataclasses import dataclass
import os
import re
import selectors
import signal
import subprocess
import time
from typing import Mapping, Sequence


class BoundedCommandError(RuntimeError):
    """A host probe failed, exceeded bounds, or could not be trusted."""


@dataclass(frozen=True, slots=True)
class BoundedCommandResult:
    returncode: int
    stdout: bytes
    stderr: bytes
    elapsed_seconds: float


_ALLOWED_ENV = frozenset({
    "PATH", "LANG", "LC_ALL", "HOME", "DOCKER_CONFIG", "DOCKER_HOST",
    "DOCKER_TLS_VERIFY", "DOCKER_CERT_PATH",
})
_ENV_NAME = re.compile(r"^[A-Z_][A-Z0-9_]{0,63}$")


def _validate_environment(environment: Mapping[str, str]) -> dict[str, str]:
    if not isinstance(environment, Mapping) or len(environment) > 8:
        raise BoundedCommandError("sandbox_probe_environment_invalid")
    result: dict[str, str] = {}
    for key, value in environment.items():
        if (type(key) is not str or not _ENV_NAME.fullmatch(key)
                or key not in _ALLOWED_ENV or type(value) is not str
                or len(value) > 4096 or any(char in value for char in ("\\x00", "\\n", "\\r"))):
            raise BoundedCommandError("sandbox_probe_environment_invalid")
        result[key] = value
    if "DOCKER_CONTEXT" in result:
        raise BoundedCommandError("sandbox_probe_context_override_forbidden")
    return result


def run_bounded_command(
    argv: Sequence[str],
    *,
    allowed_executables: Sequence[str],
    environment: Mapping[str, str],
    timeout_seconds: float = 5.0,
    max_output_bytes: int = 256 * 1024,
) -> BoundedCommandResult:
    """Run an explicitly allowlisted absolute executable with bounded output."""
    if os.name != "posix":
        raise BoundedCommandError("sandbox_probe_requires_posix_process_groups")
    if (not isinstance(argv, (tuple, list)) or not argv or len(argv) > 64
            or any(type(arg) is not str or not arg or len(arg) > 4096 or "\\x00" in arg for arg in argv)):
        raise BoundedCommandError("sandbox_probe_argv_invalid")
    executable = argv[0]
    if (not os.path.isabs(executable) or os.path.normpath(executable) != executable
            or type(allowed_executables) not in (tuple, list)
            or executable not in allowed_executables
            or any(type(item) is not str or not os.path.isabs(item) for item in allowed_executables)):
        raise BoundedCommandError("sandbox_probe_executable_not_allowlisted")
    if (type(timeout_seconds) not in (int, float) or isinstance(timeout_seconds, bool)
            or not 0.1 <= timeout_seconds <= 60):
        raise BoundedCommandError("sandbox_probe_timeout_invalid")
    if type(max_output_bytes) is not int or not 1 <= max_output_bytes <= 1_048_576:
        raise BoundedCommandError("sandbox_probe_output_limit_invalid")
    clean_env = _validate_environment(environment)

    started = time.monotonic()
    try:
        process = subprocess.Popen(
            list(argv),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd="/",
            env=clean_env,
            shell=False,
            close_fds=True,
            start_new_session=True,
            bufsize=0,
        )
    except (OSError, ValueError):
        raise BoundedCommandError("sandbox_probe_spawn_failed") from None

    assert process.stdout is not None and process.stderr is not None
    selector = selectors.DefaultSelector()
    streams = {
        process.stdout.fileno(): ("stdout", process.stdout),
        process.stderr.fileno(): ("stderr", process.stderr),
    }
    output = {"stdout": bytearray(), "stderr": bytearray()}
    total = 0
    deadline = started + float(timeout_seconds)
    try:
        for fd, (name, stream) in streams.items():
            os.set_blocking(fd, False)
            selector.register(fd, selectors.EVENT_READ, name)
        while selector.get_map():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise BoundedCommandError("sandbox_probe_timeout")
            events = selector.select(min(remaining, 0.25))
            for key, _ in events:
                try:
                    chunk = os.read(key.fd, min(16 * 1024, max_output_bytes - total + 1))
                except BlockingIOError:
                    continue
                if not chunk:
                    selector.unregister(key.fd)
                    continue
                total += len(chunk)
                if total > max_output_bytes:
                    raise BoundedCommandError("sandbox_probe_output_limit_exceeded")
                output[key.data].extend(chunk)
            if process.poll() is not None and not selector.get_map():
                break
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise BoundedCommandError("sandbox_probe_timeout")
        try:
            returncode = process.wait(timeout=remaining)
        except subprocess.TimeoutExpired:
            raise BoundedCommandError("sandbox_probe_timeout") from None
        if returncode != 0:
            raise BoundedCommandError("sandbox_probe_nonzero_exit")
        return BoundedCommandResult(
            returncode=returncode,
            stdout=bytes(output["stdout"]),
            stderr=bytes(output["stderr"]),
            elapsed_seconds=max(0.0, time.monotonic() - started),
        )
    except BoundedCommandError:
        raise
    except (OSError, ValueError, selectors.SelectorError):
        raise BoundedCommandError("sandbox_probe_collection_failed") from None
    finally:
        try:
            selector.close()
        finally:
            if process.poll() is None:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    pass
            for stream in (process.stdout, process.stderr):
                try:
                    stream.close()
                except OSError:
                    pass
