"""Explicitly approved workspace edits and allow-listed test execution.

This module is intentionally not a sandbox. It requires a trusted principal resolver,
a digest-bound approval callback, an explicit path allow-list, and explicit test targets.
It never accepts shell command strings or executes model-generated commands.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import time
from typing import Callable, Mapping, Sequence

from automation.authorized_read_tools import ToolPrincipal, ToolInputError, ToolAuthorizationError

_MAX_CHANGES = 8
_MAX_FILE_BYTES = 256 * 1024
_MAX_PATCH_BYTES = 1024 * 1024
_MAX_OUTPUT_BYTES = 64 * 1024
_MAX_TEST_TIMEOUT = 120
_MAX_TEST_SNAPSHOT_FILES = 20000
_MAX_TEST_SNAPSHOT_BYTES = 128 * 1024 * 1024
_SAFE_MODULE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*$")
_BLOCKED_PARTS = frozenset({".git", ".venv", "venv", "node_modules", "__pycache__", ".ssh", ".aws", ".azure", ".config"})
_SECRET_PART = re.compile(r"(^\.env($|\.)|secret|credential|password|token|private.?key|id_rsa|id_ed25519)", re.I)


class WorkspaceChangeError(RuntimeError):
    """An approved workspace change could not be safely applied."""


@dataclass(frozen=True)
class FileChange:
    path: str
    expected_sha256: str
    content: str


@dataclass(frozen=True)
class ChangeResult:
    change_id: str
    actor_id: str
    changed_paths: tuple[str, ...]
    content_digest: str


@dataclass(frozen=True)
class TestRunResult:
    target: str
    exit_code: int
    timed_out: bool
    duration_seconds: float
    stdout: str
    stderr: str


def _validate_principal(principal: ToolPrincipal, trusted: Callable[[ToolPrincipal], bool], permission: str) -> None:
    if not isinstance(principal, ToolPrincipal):
        raise ToolAuthorizationError("trusted authenticated principal required.")
    try:
        allowed = trusted(principal) is True
    except Exception:
        allowed = False
    if not allowed or not isinstance(principal.actor_id, str) or not principal.actor_id.strip():
        raise ToolAuthorizationError("principal validation failed closed.")
    if not isinstance(principal.permissions, frozenset) or permission not in principal.permissions:
        raise ToolAuthorizationError("required workspace permission is missing.")


def _safe_existing_file(root: Path, relative: str) -> Path:
    if not isinstance(relative, str) or not relative.strip() or len(relative) > 1000 or "\x00" in relative:
        raise ToolInputError("path must be bounded relative text.")
    candidate = Path(relative)
    if candidate.is_absolute() or any(part in {"", ".."} for part in candidate.parts):
        raise ToolInputError("absolute paths and parent traversal are not allowed.")
    if any(part in _BLOCKED_PARTS or _SECRET_PART.search(part) for part in candidate.parts):
        raise ToolInputError("path is excluded by workspace policy.")
    target = root / candidate
    # Reject symlinks at every existing path component; resolution alone would follow them.
    cursor = root
    for part in candidate.parts:
        cursor = cursor / part
        if cursor.is_symlink():
            raise ToolInputError("symlink paths are not allowed for workspace edits.")
    try:
        resolved = target.resolve(strict=True)
        resolved.relative_to(root)
    except (OSError, RuntimeError, ValueError) as exc:
        raise ToolInputError("path must resolve to an existing file inside the workspace.") from exc
    if not resolved.is_file() or resolved == root:
        raise ToolInputError("path must identify an existing regular file.")
    if resolved.stat().st_size > _MAX_FILE_BYTES:
        raise ToolInputError("existing file exceeds the edit size limit.")
    return resolved


class ApprovedWorkspaceChanges:
    """Apply digest-bound edits only after trusted authorization and explicit approval."""

    def __init__(
        self,
        workspace: str | Path,
        *,
        trusted_principal: Callable[[ToolPrincipal], bool],
        approve_change: Callable[[str, str, str], bool],
        audit: Callable[[dict], None],
        allowed_paths: Sequence[str],
    ):
        root = Path(workspace).expanduser().resolve()
        if not root.is_dir():
            raise ValueError("workspace must be an existing directory.")
        if not all(callable(fn) for fn in (trusted_principal, approve_change, audit)):
            raise TypeError("trusted principal, approval, and audit callbacks are required.")
        if not isinstance(allowed_paths, (tuple, list)) or not allowed_paths:
            raise ValueError("explicit allowed_paths are required.")
        self.root = root
        self.trusted_principal = trusted_principal
        self.approve_change = approve_change
        self.audit = audit
        self.allowed_paths = frozenset(allowed_paths)

    def _audit(self, actor: str, action: str, outcome: str, digest: str, paths: Sequence[str]) -> None:
        try:
            self.audit({"actor_id": actor[:200], "action": action, "outcome": outcome,
                        "content_digest": digest, "paths": list(paths)[:_MAX_CHANGES]})
        except Exception as exc:
            raise RuntimeError("audit unavailable; workspace operation denied.") from exc

    def apply(self, *, principal: ToolPrincipal, changes: Sequence[FileChange]) -> ChangeResult:
        _validate_principal(principal, self.trusted_principal, "workspace:write")
        if not isinstance(changes, (tuple, list)) or not 1 <= len(changes) <= _MAX_CHANGES:
            raise ToolInputError("one to eight file changes are required.")
        normalized = []
        seen = set()
        total = 0
        for change in changes:
            if not isinstance(change, FileChange):
                raise ToolInputError("each change must be a FileChange.")
            if change.path not in self.allowed_paths or change.path in seen:
                raise ToolAuthorizationError("path is not explicitly allowed or is duplicated.")
            seen.add(change.path)
            if not isinstance(change.expected_sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", change.expected_sha256):
                raise ToolInputError("expected_sha256 must be a lowercase SHA-256 digest.")
            if not isinstance(change.content, str) or "\x00" in change.content:
                raise ToolInputError("file content must be text without NUL bytes.")
            encoded = change.content.encode("utf-8")
            total += len(encoded)
            if len(encoded) > _MAX_FILE_BYTES or total > _MAX_PATCH_BYTES:
                raise ToolInputError("proposed changes exceed the size limit.")
            target = _safe_existing_file(self.root, change.path)
            current = target.read_bytes()
            actual = hashlib.sha256(current).hexdigest()
            if actual != change.expected_sha256:
                raise WorkspaceChangeError("file changed since proposal; refresh and reapprove.")
            normalized.append((change.path, target, current, encoded))
        digest_input = [{"path": path, "expected_sha256": hashlib.sha256(old).hexdigest(),
                         "new_sha256": hashlib.sha256(new).hexdigest()} for path, _, old, new in normalized]
        digest = hashlib.sha256(json.dumps(digest_input, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        change_id = "chg_" + digest[:24]
        self._audit(principal.actor_id, "workspace.apply", "requested", digest, [x[0] for x in normalized])
        try:
            approved = self.approve_change(principal.actor_id, change_id, digest) is True
        except Exception:
            approved = False
        if not approved:
            self._audit(principal.actor_id, "workspace.apply", "denied", digest, [x[0] for x in normalized])
            raise ToolAuthorizationError("explicit approval for this exact change digest is required.")

        staged = []
        replaced = []
        try:
            for relative, target, old, new in normalized:
                fd, temp_name = tempfile.mkstemp(prefix=".yuki-stage-", dir=str(target.parent))
                with os.fdopen(fd, "wb") as handle:
                    handle.write(new)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.chmod(temp_name, target.stat().st_mode & 0o777)
                staged.append((relative, target, old, Path(temp_name), target.stat().st_mode & 0o777))
            # Recheck all source digests immediately before replacing any file.
            for relative, target, old, _, _mode in staged:
                if hashlib.sha256(target.read_bytes()).digest() != hashlib.sha256(old).digest():
                    raise WorkspaceChangeError("file changed during approval; no changes applied.")
            for relative, target, old, temp_path, original_mode in staged:
                os.replace(temp_path, target)
                replaced.append((relative, target, old, original_mode))
            # Treat failure to persist the success audit event as an operation failure.
            self._audit(principal.actor_id, "workspace.apply", "succeeded", digest, [x[0] for x in normalized])
        except Exception as exc:
            rollback_errors = []
            for _, target, old, original_mode in reversed(replaced):
                try:
                    fd, restore_name = tempfile.mkstemp(prefix=".yuki-restore-", dir=str(target.parent))
                    with os.fdopen(fd, "wb") as handle:
                        handle.write(old)
                        handle.flush()
                        os.fsync(handle.fileno())
                    os.chmod(restore_name, original_mode)
                    os.replace(restore_name, target)
                except Exception as rollback_exc:
                    rollback_errors.append(type(rollback_exc).__name__)
            for _, _, _, temp_path, _mode in staged:
                try:
                    temp_path.unlink(missing_ok=True)
                except OSError:
                    pass
            self._audit(principal.actor_id, "workspace.apply", "failed", digest, [x[0] for x in normalized])
            if rollback_errors:
                raise WorkspaceChangeError("change failed and rollback needs operator attention.") from exc
            raise WorkspaceChangeError("change failed; replaced files were rolled back.") from exc
        return ChangeResult(change_id, principal.actor_id, tuple(x[0] for x in normalized), digest)


class ApprovedTestRunner:
    """Run allow-listed unittest targets on the host; this is NOT a sandbox.

    Tests execute with the current OS user's permissions and can access the workspace,
    inherited host resources, and any reachable local data. Use only with trusted code.
    """

    isolation_level = "host"

    def __init__(
        self,
        workspace: str | Path,
        *,
        trusted_principal: Callable[[ToolPrincipal], bool],
        approve_run: Callable[[str, str, str], bool],
        audit: Callable[[dict], None],
        allowed_test_modules: Sequence[str],
        timeout_seconds: int = 60,
    ):
        root = Path(workspace).expanduser().resolve()
        if not root.is_dir():
            raise ValueError("workspace must be an existing directory.")
        if not all(callable(fn) for fn in (trusted_principal, approve_run, audit)):
            raise TypeError("trusted principal, approval, and audit callbacks are required.")
        if not isinstance(allowed_test_modules, (tuple, list)) or not allowed_test_modules:
            raise ValueError("explicit allowed_test_modules are required.")
        if any(not isinstance(m, str) or not _SAFE_MODULE.fullmatch(m) for m in allowed_test_modules):
            raise ValueError("test targets must be dotted Python module names.")
        if type(timeout_seconds) is not int or not 1 <= timeout_seconds <= _MAX_TEST_TIMEOUT:
            raise ValueError("timeout_seconds must be between 1 and 120.")
        self.root = root
        self.trusted_principal = trusted_principal
        self.approve_run = approve_run
        self.audit = audit
        self.allowed_test_modules = frozenset(allowed_test_modules)
        self.timeout_seconds = timeout_seconds

    def run(self, *, principal: ToolPrincipal, test_module: str) -> TestRunResult:
        _validate_principal(principal, self.trusted_principal, "tests:execute")
        if not isinstance(test_module, str) or test_module not in self.allowed_test_modules:
            raise ToolAuthorizationError("test target is not allow-listed.")
        target_path = self.root.joinpath(*test_module.split("."))
        module_file = target_path.with_suffix(".py")
        package_file = target_path / "__init__.py"
        source_file = module_file if module_file.is_file() else package_file
        try:
            source_file.resolve(strict=True).relative_to(self.root)
            cursor = self.root
            for part in source_file.relative_to(self.root).parts:
                cursor = cursor / part
                if cursor.is_symlink():
                    raise ToolInputError("symlink test targets are not allowed.")
        except (OSError, RuntimeError, ValueError) as exc:
            raise ToolInputError("test target must resolve inside the workspace.") from exc
        if not source_file.is_file():
            raise ToolInputError("allow-listed test module is missing from the workspace.")

        # Snapshot the complete non-secret workspace, not just the selected test
        # module: tests can import application modules and package initializers.
        # Excluded directories/secrets are deliberately unavailable to the child.
        snapshot_files = []
        total_snapshot_bytes = 0
        for directory, subdirs, filenames in os.walk(self.root, topdown=True, followlinks=False):
            current = Path(directory)
            kept_dirs = []
            for dirname in sorted(subdirs):
                candidate = current / dirname
                if dirname in _BLOCKED_PARTS or _SECRET_PART.search(dirname) or candidate.is_symlink():
                    continue
                kept_dirs.append(dirname)
            subdirs[:] = kept_dirs
            for filename in sorted(filenames):
                item = current / filename
                relative = item.relative_to(self.root)
                if any(part in _BLOCKED_PARTS or _SECRET_PART.search(part) for part in relative.parts):
                    continue
                if item.is_symlink() or not item.is_file():
                    continue
                total_snapshot_bytes += item.stat().st_size
                if len(snapshot_files) >= _MAX_TEST_SNAPSHOT_FILES or total_snapshot_bytes > _MAX_TEST_SNAPSHOT_BYTES:
                    raise ToolInputError("workspace exceeds the bounded approved-test snapshot limits.")
                snapshot_files.append(item)
        if source_file not in snapshot_files:
            raise ToolInputError("selected test target is excluded from the approved snapshot.")

        def source_manifest():
            manifest = []
            total_bytes = 0
            for item in snapshot_files:
                try:
                    relative = item.relative_to(self.root).as_posix()
                    resolved = item.resolve(strict=True)
                    resolved.relative_to(self.root)
                    cursor = self.root
                    for part in Path(relative).parts:
                        cursor = cursor / part
                        if cursor.is_symlink():
                            raise ToolInputError("symlink paths are not allowed in test snapshots.")
                    if not resolved.is_file():
                        raise ToolInputError("snapshot source must be a regular file.")
                    remaining = _MAX_TEST_SNAPSHOT_BYTES - total_bytes
                    with resolved.open("rb") as source:
                        payload = source.read(remaining + 1)
                    if len(payload) > remaining:
                        raise ToolInputError("workspace exceeds the bounded approved-test snapshot size.")
                    total_bytes += len(payload)
                except (OSError, RuntimeError, ValueError) as exc:
                    raise ToolInputError("workspace source changed or escaped during snapshot preparation.") from exc
                manifest.append({"path": relative, "sha256": hashlib.sha256(payload).hexdigest()})
            return manifest

        source_manifest_before = source_manifest()
        run_digest = hashlib.sha256(json.dumps({
            "module": test_module,
            "sources": source_manifest_before,
            "python": f"{sys.version_info.major}.{sys.version_info.minor}",
        }, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        run_id = "test_" + run_digest[:24]
        try:
            approved = self.approve_run(principal.actor_id, run_id, run_digest) is True
        except Exception:
            approved = False
        if not approved:
            self._record(principal.actor_id, "tests.run", "denied", run_digest, test_module)
            raise ToolAuthorizationError("explicit approval for this test target and source digest is required.")
        try:
            if source_manifest() != source_manifest_before:
                self._record(principal.actor_id, "tests.run", "stale_after_approval", run_digest, test_module)
                raise WorkspaceChangeError("test source changed after approval; request approval again.")
        except ToolInputError:
            self._record(principal.actor_id, "tests.run", "stale_after_approval", run_digest, test_module)
            raise
        # Stage the complete digest-approved workspace (minus excluded secrets
        # and tool/cache directories). The child never imports the mutable live
        # workspace. This remains a trusted-code host runner, not a sandbox.
        snapshot_context = tempfile.TemporaryDirectory(prefix="yuki-approved-tests-")
        try:
            snapshot_root = Path(snapshot_context.name)
            expected_by_path = {entry["path"]: entry["sha256"] for entry in source_manifest_before}
            staged_total_bytes = 0
            for item in snapshot_files:
                relative = item.relative_to(self.root).as_posix()
                remaining = _MAX_TEST_SNAPSHOT_BYTES - staged_total_bytes
                with item.open("rb") as source:
                    payload = source.read(remaining + 1)
                if len(payload) > remaining:
                    raise WorkspaceChangeError("approved test snapshot exceeded its size limit.")
                staged_total_bytes += len(payload)
                actual_digest = hashlib.sha256(payload).hexdigest()
                if actual_digest != expected_by_path.get(relative):
                    raise WorkspaceChangeError("test source changed while creating the approved snapshot.")
                destination = snapshot_root / relative
                destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                destination.write_bytes(payload)
                staged_digest = hashlib.sha256(destination.read_bytes()).hexdigest()
                if staged_digest != actual_digest:
                    raise WorkspaceChangeError("approved test snapshot failed digest verification.")
                os.chmod(destination, 0o400)
            # Make the staged tree non-writable before the child is launched.
            for directory, _subdirs, _files in os.walk(snapshot_root, topdown=False):
                os.chmod(directory, 0o500)
            self._record(principal.actor_id, "tests.run", "started", run_digest, test_module)
            env = {"PATH": os.environ.get("PATH", ""), "PYTHONPATH": str(snapshot_root),
                   "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1",
                   "PYTHONDONTWRITEBYTECODE": "1"}
            start = time.monotonic()
            timed_out = False
            try:
                # Spool output to disk so a noisy test cannot exhaust worker memory.
                # On POSIX, isolate the process group and kill descendants on timeout.
                with tempfile.TemporaryFile() as stdout_file, tempfile.TemporaryFile() as stderr_file:
                    process = subprocess.Popen(
                        [sys.executable, "-m", "unittest", test_module, "-v"],
                        cwd=str(snapshot_root), env=env, stdin=subprocess.DEVNULL,
                        stdout=stdout_file, stderr=stderr_file, shell=False,
                        start_new_session=(os.name == "posix"),
                    )
                    try:
                        process.wait(timeout=self.timeout_seconds)
                    except subprocess.TimeoutExpired:
                        timed_out = True
                        if os.name == "posix":
                            try:
                                os.killpg(process.pid, signal.SIGKILL)
                            except ProcessLookupError:
                                pass
                        else:
                            process.kill()
                        process.wait()
                    exit_code = 124 if timed_out else process.returncode
                    stdout_file.seek(0)
                    stderr_file.seek(0)
                    stdout = stdout_file.read(_MAX_OUTPUT_BYTES).decode("utf-8", errors="replace")
                    stderr = stderr_file.read(_MAX_OUTPUT_BYTES).decode("utf-8", errors="replace")
            except BaseException:
                # A started event must not be the final ledger entry if launch or
                # supervision fails before a normal result can be recorded.
                self._record(principal.actor_id, "tests.run", "failed", run_digest, test_module)
                raise
            duration = round(time.monotonic() - start, 3)
            outcome = "timed_out" if timed_out else ("succeeded" if exit_code == 0 else "failed")
            self._record(principal.actor_id, "tests.run", outcome, run_digest, test_module)
            return TestRunResult(test_module, exit_code, timed_out, duration, stdout, stderr)
        except BaseException:
            raise
        finally:
            # The staged tree is read-only to the child; restore owner write
            # permission solely for deterministic parent-side cleanup.
            if snapshot_root.exists():
                for directory, _subdirs, files in os.walk(snapshot_root, topdown=False):
                    for filename in files:
                        try:
                            os.chmod(Path(directory) / filename, 0o600)
                        except OSError:
                            pass
                    try:
                        os.chmod(directory, 0o700)
                    except OSError:
                        pass
            snapshot_context.cleanup()

    def _record(self, actor: str, action: str, outcome: str, digest: str, target: str) -> None:
        try:
            self.audit({"actor_id": actor[:200], "action": action, "outcome": outcome,
                        "content_digest": digest, "target": target[:200]})
        except Exception as exc:
            raise RuntimeError("audit unavailable; test operation denied.") from exc
