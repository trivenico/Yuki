"""Owner-authorized, atomic installation of verified data-only Agent Skills.

This module writes only resources already verified against a complete immutable
Git tree. It never imports, executes, or activates third-party code. The host
must provide a trusted approval verifier backed by durable owner consent.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import tempfile
from datetime import datetime, timezone
from threading import RLock
from typing import Callable

from core.portable_paths import data_root, ensure_private_directory, validate_portable_relative_path
from core.skill_resource_verification import VerifiedSkillResource, VerifiedSkillTree


_INSTALL_LOCK = RLock()
_MAX_RESOURCES = 128
_MAX_TOTAL_BYTES = 1024 * 1024


@contextmanager
def _installation_lock(root: Path):
    """Hold a crash-released OS advisory lock across the publish transaction.

    The lock file is intentionally persistent: unlinking a locked inode can
    let another process create and lock a different inode at the same path.
    The OS releases the advisory lock automatically if the process exits.
    """
    lock_path = root / ".install.lock"
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(lock_path, flags, 0o600)
    acquired = False
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise RuntimeError("skill_install_lock_not_regular_file")
        if os.name == "nt":
            import msvcrt
            if os.fstat(descriptor).st_size == 0:
                os.write(descriptor, b"\0")
                os.fsync(descriptor)
            os.lseek(descriptor, 0, os.SEEK_SET)
            try:
                msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
            except OSError:
                raise RuntimeError("skill_install_transaction_busy") from None
            acquired = True
        elif os.name == "posix":
            import fcntl
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise RuntimeError("skill_install_transaction_busy") from None
            acquired = True
        else:
            raise RuntimeError("skill_install_os_lock_unsupported")
        yield
    finally:
        if acquired:
            if os.name == "nt":
                import msvcrt
                os.lseek(descriptor, 0, os.SEEK_SET)
                msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)
            elif os.name == "posix":
                import fcntl
                fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)


@dataclass(frozen=True)
class InstalledSkill:
    install_id: str
    directory: Path
    tree_digest: str
    resource_count: int
    total_bytes: int


def _canonical_tree(tree: VerifiedSkillTree) -> tuple[dict, str]:
    if not isinstance(tree, VerifiedSkillTree):
        raise TypeError("verified_skill_tree_required")
    if (
        not isinstance(tree.repository, str)
        or not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}", tree.repository)
        or not isinstance(tree.commit, str)
        or not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", tree.commit)
        or not isinstance(tree.skill_path, str)
        or not tree.skill_path
        or not isinstance(tree.resources, tuple)
        or not 1 <= len(tree.resources) <= _MAX_RESOURCES
        or isinstance(tree.total_bytes, bool)
        or not isinstance(tree.total_bytes, int)
    ):
        raise ValueError("verified_skill_tree_metadata_invalid")
    validate_portable_relative_path(tree.skill_path, max_length=240, max_depth=16)
    items = list(tree.resources)
    if any(not isinstance(item, VerifiedSkillResource) for item in items):
        raise ValueError("verified_skill_resource_invalid")
    items.sort(key=lambda resource: resource.path if isinstance(resource.path, str) else "")
    object_format = "sha1" if len(tree.commit) == 40 else "sha256"
    resources = []
    seen = set()
    folded_components: dict[str, str] = {}
    total = 0
    manifest_content = None
    for item in items:
        path = item.path
        try:
            validate_portable_relative_path(path, max_length=1024, max_depth=16)
        except ValueError:
            raise ValueError("skill_install_resource_path_invalid") from None
        folded = path.casefold()
        if folded in seen:
            raise ValueError("verified_skill_resource_path_collision")
        seen.add(folded)
        parts = path.split("/")
        for index in range(1, len(parts) + 1):
            prefix = "/".join(parts[:index])
            folded_prefix = prefix.casefold()
            previous_prefix = folded_components.setdefault(folded_prefix, prefix)
            if (previous_prefix != prefix
                    or (index < len(parts) and folded_prefix in seen)):
                raise ValueError("verified_skill_resource_path_collision")
        if (
            not isinstance(item.content, bytes)
            or isinstance(item.size, bool)
            or not isinstance(item.size, int)
            or len(item.content) != item.size
        ):
            raise ValueError("verified_skill_resource_content_invalid")
        if (
            not isinstance(item.sha, str)
            or len(item.sha) != len(tree.commit)
            or any(c not in "0123456789abcdef" for c in item.sha)
        ):
            raise ValueError("verified_skill_resource_sha_invalid")
        header = b"blob " + str(len(item.content)).encode("ascii") + b"\0"
        digest = (
            hashlib.sha1(header + item.content).hexdigest()
            if object_format == "sha1"
            else hashlib.sha256(header + item.content).hexdigest()
        )
        if digest != item.sha:
            raise ValueError("verified_skill_resource_digest_mismatch")
        total += len(item.content)
        if total > _MAX_TOTAL_BYTES:
            raise ValueError("verified_skill_tree_size_limit")
        if path == "SKILL.md":
            manifest_content = item.content
        resources.append({
            "path": path,
            "sha": item.sha,
            "size": item.size,
            "content_sha256": hashlib.sha256(item.content).hexdigest(),
        })
    if manifest_content is None:
        raise ValueError("verified_skill_manifest_missing")
    if total != tree.total_bytes:
        raise ValueError("verified_skill_tree_total_mismatch")
    from core.skill_packs import read_skill_pack_bytes
    read_skill_pack_bytes(manifest_content, ".md")
    identity = {
        "repository": tree.repository,
        "commit": tree.commit,
        "skill_path": tree.skill_path,
        "resources": resources,
        "total_bytes": total,
    }
    encoded = json.dumps(identity, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return identity, hashlib.sha256(encoded).hexdigest()

def verified_skill_tree_digest(tree: VerifiedSkillTree) -> str:
    """Return the canonical SHA-256 digest used to bind local install approval."""
    return _canonical_tree(tree)[1]


def _write_file(path: Path, content: bytes) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    descriptor = os.open(path, flags, 0o600)
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(content)
        handle.flush()
        os.fsync(handle.fileno())


def install_verified_skill(
    tree: VerifiedSkillTree,
    *,
    owner_id: str,
    confirm: bool,
    verify_owner_approval: Callable[..., bool],
    directory: str | Path | None = None,
) -> InstalledSkill:
    """Install verified data only after a trusted owner approval check.

    verify_owner_approval must be a host-owned, durable verifier. It receives
    the owner, immutable source identity and full tree digest; it must return
    the literal True. A UI checkbox or caller-provided boolean is insufficient.
    """
    if confirm is not True:
        raise PermissionError("explicit_skill_install_confirmation_required")
    if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 160:
        raise ValueError("skill_install_owner_required")
    if not callable(verify_owner_approval):
        raise PermissionError("trusted_skill_owner_approval_unavailable")

    identity, tree_digest = _canonical_tree(tree)
    try:
        approved = verify_owner_approval(
            owner_id=owner_id.strip(),
            operation="install",
            repository=identity["repository"],
            commit=identity["commit"],
            skill_path=identity["skill_path"],
            tree_digest=tree_digest,
        )
    except Exception:
        raise PermissionError("skill_owner_approval_verification_failed") from None
    if approved is not True:
        raise PermissionError("skill_owner_approval_required")

    requested_root = Path(directory).expanduser() if directory is not None else (
        data_root() / "external_skills" / "installed"
    )
    if requested_root.exists() and requested_root.is_symlink():
        raise ValueError("skill_install_root_reparse_point")
    root = ensure_private_directory(requested_root)
    if root.is_symlink() or not root.is_dir():
        raise ValueError("skill_install_root_unsafe")
    if os.name == "posix":
        root.chmod(0o700)

    install_id = hashlib.sha256(
        (identity["repository"] + "\0" + identity["skill_path"] + "\0" + identity["commit"]).encode("utf-8")
    ).hexdigest()
    target = root / install_id
    with _INSTALL_LOCK, _installation_lock(root):
        if target.exists() or target.is_symlink():
            raise FileExistsError("external_skill_version_already_installed")
        staging = Path(tempfile.mkdtemp(prefix=".skill-stage-", dir=str(root)))
        try:
            if os.name == "posix":
                staging.chmod(0o700)
            for resource in tree.resources:
                destination = staging.joinpath(*resource.path.split("/"))
                _write_file(destination, resource.content)
            provenance = {
                "schema_version": 1,
                **identity,
                "owner_id": owner_id.strip(),
                "tree_digest": tree_digest,
                "installed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "execution_enabled": False,
                "trust_state": "installed_untrusted",
            }
            _write_file(
                staging / "YUKI_PROVENANCE.json",
                (json.dumps(provenance, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8"),
            )
            if os.name == "posix":
                directory_fd = os.open(staging, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
            os.rename(staging, target)
            if os.name == "posix":
                root_fd = os.open(root, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
                try:
                    os.fsync(root_fd)
                finally:
                    os.close(root_fd)
        except Exception:
            shutil.rmtree(staging, ignore_errors=True)
            raise
    return InstalledSkill(
        install_id=install_id,
        directory=target,
        tree_digest=tree_digest,
        resource_count=len(tree.resources),
        total_bytes=tree.total_bytes,
    )
