"""Permission-checked, read-only workspace tools for specialist agents.

The caller must supply a principal created by trusted application authentication
code, never directly from request JSON. This module intentionally has no write,
shell, process, network, or Git mutation tools.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
import stat
import weakref
from pathlib import Path
import re
from typing import Any, Callable, Mapping

from core.authorization import AuthorizationRequest, Principal
from core.authorization_gateway import AuthorizationGateway

_MAX_ARGUMENT_BYTES = 16 * 1024
_MAX_FILE_BYTES = 256 * 1024
_MAX_LIST_RESULTS = 200
_MAX_SEARCH_FILES = 500
_MAX_SEARCH_RESULTS = 50
_MAX_SEARCH_BYTES = 2 * 1024 * 1024
_MAX_QUERY_CHARS = 300
_BLOCKED_PARTS = frozenset({
    ".git", ".venv", "venv", "node_modules", "__pycache__", ".ssh",
    ".aws", ".azure", ".config",
})
_SECRET_NAME = re.compile(
    r"(^\.env($|\.)|secret|credential|password|token|private.?key|id_rsa|id_ed25519)",
    re.IGNORECASE,
)


class ToolAuthorizationError(PermissionError):
    """A principal is not permitted to invoke a tool."""


class ToolInputError(ValueError):
    """Tool input is malformed or exceeds configured bounds."""


@dataclass(frozen=True)
class ToolPrincipal:
    actor_id: str
    permissions: frozenset[str]


@dataclass(frozen=True)
class ToolResult:
    tool_name: str
    data: dict[str, Any]


@dataclass(frozen=True)
class _Tool:
    permission: str
    handler: Callable[[Mapping[str, Any]], dict[str, Any]]


class AuthorizedReadOnlyTools:
    """Small explicit tool registry for bounded workspace inspection."""

    def __init__(
        self,
        workspace: str | Path,
        *,
        audit: Callable[[dict[str, Any]], None],
        principal_is_trusted: Callable[[ToolPrincipal], bool],
        authorization_gateway: AuthorizationGateway | None = None,
        principal_for_tool_principal: Callable[[ToolPrincipal], Principal] | None = None,
        policy_revision: str | None = None,
        task_id: str | None = None,
        delegation_id: str | None = None,
        approval_id: str | None = None,
    ) -> None:
        root = Path(workspace).expanduser().resolve()
        if not root.exists() or not root.is_dir():
            raise ValueError("workspace must be an existing directory.")
        if not callable(audit) or not callable(principal_is_trusted):
            raise TypeError("audit and principal_is_trusted callbacks are required.")
        if authorization_gateway is not None and not isinstance(authorization_gateway, AuthorizationGateway):
            raise TypeError("authorization_gateway must be an AuthorizationGateway")
        if (authorization_gateway is None) != (principal_for_tool_principal is None):
            raise ValueError("central gateway and trusted principal resolver must be configured together")
        if principal_for_tool_principal is not None and not callable(principal_for_tool_principal):
            raise TypeError("principal_for_tool_principal must be callable")
        self._root = root
        self._root_fd = None
        if hasattr(os, "O_NOFOLLOW") and os.open in os.supports_dir_fd:
            try:
                self._root_fd = os.open(
                    root, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | os.O_NOFOLLOW
                )
            except OSError as exc:
                raise ValueError("workspace root cannot be pinned safely.") from exc
        self._root_finalizer = (
            weakref.finalize(self, os.close, self._root_fd) if self._root_fd is not None else None
        )
        self._audit = audit
        self._principal_is_trusted = principal_is_trusted
        self._authorization_gateway = authorization_gateway
        self._principal_for_tool_principal = principal_for_tool_principal
        self._policy_revision = policy_revision
        self._task_id = task_id
        self._delegation_id = delegation_id
        self._approval_id = approval_id
        self._tools: dict[str, _Tool] = {
            "workspace.list": _Tool("workspace:read", self._list_files),
            "workspace.read": _Tool("workspace:read", self._read_file),
            "workspace.search": _Tool("workspace:read", self._search_text),
        }

    @property
    def tool_names(self) -> tuple[str, ...]:
        return tuple(sorted(self._tools))

    def close(self) -> None:
        """Release the pinned workspace directory descriptor."""
        if self._root_finalizer is not None and self._root_finalizer.alive:
            self._root_finalizer()

    def execute(
        self,
        *,
        principal: ToolPrincipal,
        tool_name: str,
        arguments: Mapping[str, Any],
    ) -> ToolResult:
        """Authorize and run one read-only tool; all denials fail closed."""
        if not isinstance(principal, ToolPrincipal):
            raise ToolAuthorizationError("trusted authenticated principal required.")
        if not callable(self._principal_is_trusted):
            raise ToolAuthorizationError("principal validation is unavailable.")
        try:
            trusted = self._principal_is_trusted(principal) is True
        except Exception:
            trusted = False
        if not trusted:
            self._record_audit(principal, str(tool_name), "denied", "untrusted_principal")
            raise ToolAuthorizationError("trusted authenticated principal required.")
        if not isinstance(principal.actor_id, str) or not principal.actor_id.strip() or len(principal.actor_id) > 200:
            raise ToolAuthorizationError("authenticated principal is invalid.")
        if not isinstance(principal.permissions, frozenset):
            raise ToolAuthorizationError("principal permissions are invalid.")
        tool = self._tools.get(tool_name) if isinstance(tool_name, str) else None
        if tool is None:
            self._record_audit(principal, str(tool_name)[:100], "denied", "unknown_tool")
            raise ToolAuthorizationError("tool is not registered.")
        if tool.permission not in principal.permissions:
            self._record_audit(principal, tool_name, "denied", "missing_permission")
            raise ToolAuthorizationError("tool permission is required.")
        if not isinstance(arguments, Mapping):
            raise ToolInputError("arguments must be an object.")
        try:
            encoded = json.dumps(dict(arguments), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        except (TypeError, ValueError) as exc:
            raise ToolInputError("arguments must be JSON-compatible.") from exc
        if len(encoded) > _MAX_ARGUMENT_BYTES:
            raise ToolInputError("arguments exceed the size limit.")

        # Resolve the actual workspace resource before central policy evaluation.
        # The path is canonicalized for policy, then securely reopened by the
        # handler using no-follow descriptor-relative operations.
        if self._authorization_gateway is not None:
            try:
                trusted_principal = self._principal_for_tool_principal(principal)
                if not isinstance(trusted_principal, Principal) or trusted_principal.principal_id != principal.actor_id:
                    raise ToolAuthorizationError("trusted principal mapping is invalid.")
                path_arg = arguments.get("path", ".")
                canonical = self._root if path_arg == "." else self._safe_path(path_arg, allow_root=True)
                relative = self._relative(self._root, canonical) if canonical != self._root else "."
                request = AuthorizationRequest(
                    principal=trusted_principal,
                    action="workspace:read",
                    resource="workspace:" + relative,
                    risk="low",
                    task_id=self._task_id,
                    delegation_id=self._delegation_id,
                    approval_id=self._approval_id,
                    expected_policy_revision=self._policy_revision,
                )
                decision = self._authorization_gateway.authorize(request)
                if getattr(decision, "allowed", None) is not True:
                    raise ToolAuthorizationError("central workspace authorization denied.")
            except ToolAuthorizationError:
                self._record_audit(principal, tool_name, "denied", "central_authorization_denied")
                raise
            except Exception as exc:
                self._record_audit(principal, tool_name, "denied", "central_authorization_unavailable")
                raise ToolAuthorizationError("central workspace authorization is unavailable.") from exc

        # The audit preflight must succeed before the handler is invoked.
        self._record_audit(principal, tool_name, "started", "authorized")
        try:
            result = tool.handler(arguments)
        except (ToolInputError, FileNotFoundError, IsADirectoryError, PermissionError):
            self._record_audit(principal, tool_name, "rejected", "input_or_path_rejected")
            raise
        except Exception as exc:
            self._record_audit(principal, tool_name, "failed", type(exc).__name__)
            raise RuntimeError("workspace tool failed safely.") from exc
        self._record_audit(principal, tool_name, "succeeded", "read_only")
        return ToolResult(tool_name=tool_name, data=result)

    def _record_audit(self, principal: ToolPrincipal, tool_name: str, outcome: str, code: str) -> None:
        actor = principal.actor_id if isinstance(principal, ToolPrincipal) and isinstance(principal.actor_id, str) else "unknown"
        event = {"actor_id": actor[:200], "tool": tool_name[:100], "outcome": outcome, "code": code[:100]}
        try:
            self._audit(event)
        except Exception as exc:
            raise RuntimeError("tool audit is unavailable; operation denied.") from exc

    def _safe_path(self, value: Any, *, allow_root: bool = False) -> Path:
        if not isinstance(value, str) or not value.strip() or len(value) > 1000 or "\x00" in value:
            raise ToolInputError("path must be bounded non-empty relative text.")
        candidate = Path(value)
        if candidate.is_absolute() or any(part == ".." for part in candidate.parts):
            raise ToolInputError("absolute paths and parent traversal are not allowed.")
        if any(part in _BLOCKED_PARTS or _SECRET_NAME.search(part) for part in candidate.parts):
            raise ToolInputError("path is excluded by workspace safety policy.")
        try:
            resolved = (self._root / candidate).resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise ToolInputError("path does not exist or cannot be resolved safely.") from exc
        try:
            relative = resolved.relative_to(self._root)
        except ValueError as exc:
            raise ToolInputError("path escapes the configured workspace.") from exc
        if not allow_root and relative == Path("."):
            raise ToolInputError("workspace root is not a file.")
        if any(part in _BLOCKED_PARTS or _SECRET_NAME.search(part) for part in relative.parts):
            raise ToolInputError("path is excluded by workspace safety policy.")
        return resolved

    @staticmethod
    def _relative(root: Path, path: Path) -> str:
        return path.relative_to(root).as_posix()

    def _open_directory_secure(self, value: Any) -> tuple[Path, int]:
        directory = self._root if value == "." else self._safe_path(value, allow_root=True)
        parts = Path(value).parts if value != "." else ()
        if self._root_fd is None or not hasattr(os, "O_NOFOLLOW"):
            raise ToolInputError("secure descriptor-relative directory access is unavailable.")
        flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | os.O_NOFOLLOW
        current_fd = os.dup(self._root_fd)
        try:
            for part in parts:
                if part in ("", "."):
                    continue
                next_fd = os.open(part, flags, dir_fd=current_fd)
                os.close(current_fd)
                current_fd = next_fd
            if not stat.S_ISDIR(os.fstat(current_fd).st_mode):
                raise ToolInputError("path must identify a directory.")
            return directory, current_fd
        except Exception:
            os.close(current_fd)
            raise

    def _list_files(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        path_arg = arguments.get("path", ".")
        directory, directory_fd = self._open_directory_secure(path_arg)
        files: list[str] = []
        try:
            children = sorted(os.listdir(directory_fd), key=lambda item: item.lower())
            truncated = False
            for name in children:
                if name in _BLOCKED_PARTS or _SECRET_NAME.search(name):
                    continue
                try:
                    metadata = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
                except OSError:
                    continue
                if stat.S_ISLNK(metadata.st_mode) or not (
                    stat.S_ISREG(metadata.st_mode) or stat.S_ISDIR(metadata.st_mode)
                ):
                    continue
                if len(files) >= _MAX_LIST_RESULTS:
                    truncated = True
                    break
                relative = self._relative(self._root, directory / name)
                files.append(relative + ("/" if stat.S_ISDIR(metadata.st_mode) else ""))
        finally:
            os.close(directory_fd)
        return {"path": self._relative(self._root, directory) if directory != self._root else ".",
                "entries": files, "truncated": truncated}

    def _read_bytes_secure(self, value: Any, *, limit: int = _MAX_FILE_BYTES) -> tuple[Path, bytes]:
        """Open beneath the workspace with no-follow descriptor-relative traversal."""
        path = self._safe_path(value)
        parts = Path(value).parts
        if not parts or not hasattr(os, "O_NOFOLLOW") or os.open not in os.supports_dir_fd:
            raise ToolInputError("secure descriptor-relative file access is unavailable.")
        directory_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | os.O_NOFOLLOW
        opened: list[int] = []
        try:
            if self._root_fd is None:
                raise ToolInputError("secure descriptor-relative file access is unavailable.")
            current_fd = os.dup(self._root_fd)
            opened.append(current_fd)
            for part in parts[:-1]:
                if part in ("", "."):
                    continue
                next_fd = os.open(part, directory_flags, dir_fd=current_fd)
                opened.append(next_fd)
                current_fd = next_fd
            file_fd = os.open(
                parts[-1], os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_NONBLOCK", 0),
                dir_fd=current_fd,
            )
            opened.append(file_fd)
            metadata = os.fstat(file_fd)
            if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
                raise ToolInputError("path must identify a regular, single-link file.")
            if metadata.st_size > limit:
                raise ToolInputError("file exceeds the read size limit.")
            chunks = []
            remaining = limit + 1
            while remaining:
                chunk = os.read(file_fd, min(65536, remaining))
                if not chunk:
                    break
                chunks.append(chunk)
                remaining -= len(chunk)
            data = b"".join(chunks)
            if len(data) > limit:
                raise ToolInputError("file exceeds the read size limit.")
            return path, data
        except (OSError, RuntimeError) as exc:
            raise ToolInputError("path changed or could not be opened safely.") from exc
        finally:
            for descriptor in reversed(opened):
                try:
                    os.close(descriptor)
                except OSError:
                    pass

    def _read_file(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        path, raw = self._read_bytes_secure(arguments.get("path"))
        try:
            content = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ToolInputError("only UTF-8 text files can be read.") from exc
        return {"path": self._relative(self._root, path), "content": content, "bytes": len(raw),
                "read_only": True, "untrusted_content": True}

    def _search_text(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        if (
            self._root_fd is None
            or not hasattr(os, "O_NOFOLLOW")
            or os.open not in os.supports_dir_fd
        ):
            raise ToolInputError("secure descriptor-relative search access is unavailable.")
        query = arguments.get("query")
        if not isinstance(query, str) or not query.strip() or len(query) > _MAX_QUERY_CHARS or "\x00" in query:
            raise ToolInputError("query must be bounded non-empty text.")
        case_sensitive = arguments.get("case_sensitive", False)
        if type(case_sensitive) is not bool:
            raise ToolInputError("case_sensitive must be a boolean.")
        base_arg = arguments.get("path", ".")
        base, base_fd = self._open_directory_secure(base_arg)
        needle = query if case_sensitive else query.casefold()
        matches: list[dict[str, Any]] = []
        scanned_files = scanned_bytes = scanned_directories = scanned_entries = 0
        truncated = False

        def visit(directory_fd: int, relative_directory: Path) -> None:
            nonlocal scanned_files, scanned_bytes, scanned_directories, scanned_entries, truncated
            if truncated:
                return
            scanned_directories += 1
            if scanned_directories > _MAX_SEARCH_FILES:
                truncated = True
                return
            directory_overflow = False
            try:
                # Never materialize an attacker-controlled directory listing in
                # full. Sort only the bounded prefix retained for this scan.
                names = []
                with os.scandir(directory_fd) as entries:
                    for entry in entries:
                        if scanned_entries >= _MAX_SEARCH_FILES:
                            directory_overflow = True
                            break
                        names.append(entry.name)
                        scanned_entries += 1
                names = sorted(names, key=lambda item: item.lower())
            except OSError:
                return
            for name in names:
                if name in _BLOCKED_PARTS or _SECRET_NAME.search(name):
                    continue
                try:
                    metadata = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
                except OSError:
                    continue
                if stat.S_ISDIR(metadata.st_mode):
                    try:
                        child_fd = os.open(
                            name,
                            os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | os.O_NOFOLLOW,
                            dir_fd=directory_fd,
                        )
                    except OSError:
                        continue
                    try:
                        opened = os.fstat(child_fd)
                        if not stat.S_ISDIR(opened.st_mode):
                            continue
                        visit(child_fd, relative_directory / name)
                    finally:
                        os.close(child_fd)
                    if truncated:
                        return
                    continue
                if not stat.S_ISREG(metadata.st_mode):
                    continue
                if scanned_files >= _MAX_SEARCH_FILES:
                    truncated = True
                    return
                relative_path = (relative_directory / name).as_posix()
                try:
                    _opened_path, raw_bytes = self._read_bytes_secure(relative_path)
                except (OSError, ValueError, ToolInputError):
                    continue
                # The directory-entry size is only a pre-open observation. A
                # concurrent writer can grow the inode before the descriptor
                # read, so enforce the aggregate budget against bytes actually
                # returned by the bounded secure read. Count undecodable files
                # too, otherwise a workspace full of binary files can bypass
                # both scan limits.
                if scanned_bytes + len(raw_bytes) > _MAX_SEARCH_BYTES:
                    truncated = True
                    return
                scanned_files += 1
                scanned_bytes += len(raw_bytes)
                try:
                    raw = raw_bytes.decode("utf-8")
                except UnicodeDecodeError:
                    continue
                for line_number, line in enumerate(raw.splitlines(), 1):
                    haystack = line if case_sensitive else line.casefold()
                    if needle in haystack:
                        matches.append({"path": relative_path, "line": line_number, "snippet": line[:500]})
                        if len(matches) >= _MAX_SEARCH_RESULTS:
                            truncated = True
                            return
            if directory_overflow:
                truncated = True

        try:
            relative_base = Path(".") if base == self._root else Path(self._relative(self._root, base))
            visit(base_fd, relative_base)
        finally:
            os.close(base_fd)
        return {
            "query": query,
            "matches": matches,
            "scanned_files": scanned_files,
            "scanned_bytes": scanned_bytes,
            "truncated": truncated,
            "untrusted_content": True,
        }
