"""Owner-scoped inventory and removal for installed, data-only Agent Skills."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import uuid

from core.json_file_store import strict_json_loads
from core.portable_paths import validate_portable_relative_path
from core.verified_skill_installer import _installation_lock

_PROVENANCE = "YUKI_PROVENANCE.json"
_MAX_RESOURCES = 128
_MAX_FILE_BYTES = 256 * 1024
_MAX_TOTAL_BYTES = 1024 * 1024
# Bound directory enumeration even when an installed tree is tampered with.
_MAX_TREE_ENTRIES = _MAX_RESOURCES * 17 + 1


@dataclass(frozen=True)
class InstalledSkillRecord:
    install_id: str
    directory: Path
    repository: str
    commit: str
    skill_path: str
    tree_digest: str
    installed_at: str
    resource_count: int
    total_bytes: int


def _root(directory: str | Path) -> Path:
    root = Path(directory).expanduser()
    if root.is_symlink():
        raise ValueError("installed_skill_root_reparse_point")
    if not root.exists() or not root.is_dir():
        return root
    # Resolve trusted ancestor aliases (for example macOS /var -> /private/var)
    # while rejecting a symlink at the managed installation-root leaf itself.
    # Comparing the unresolved spelling to the canonical path incorrectly rejects
    # ordinary platform temp/workspace paths.
    try:
        return root.resolve(strict=root.exists())
    except OSError:
        raise ValueError("installed_skill_root_path_invalid") from None


def _record(root: Path, target: Path, owner_id: str) -> InstalledSkillRecord:
    if target.is_symlink() or not target.is_dir() or target.parent != root:
        raise ValueError("installed_skill_directory_unsafe")
    install_id = target.name
    if len(install_id) != 64 or any(c not in "0123456789abcdef" for c in install_id):
        raise ValueError("installed_skill_id_invalid")
    provenance_path = target / _PROVENANCE
    if provenance_path.is_symlink() or not provenance_path.is_file():
        raise ValueError("installed_skill_provenance_missing")
    try:
        provenance_stat = provenance_path.lstat()
    except OSError:
        raise ValueError("installed_skill_provenance_missing") from None
    if not stat.S_ISREG(provenance_stat.st_mode) or provenance_stat.st_nlink != 1:
        raise ValueError("installed_skill_provenance_hardlink_or_special_file")
    try:
        raw = provenance_path.read_bytes()
        if len(raw) > 64 * 1024:
            raise ValueError("installed_skill_provenance_oversized")
        provenance = strict_json_loads(raw.decode("utf-8"))
    except (OSError, UnicodeError, ValueError, RecursionError):
        raise ValueError("installed_skill_provenance_invalid") from None
    if not isinstance(provenance, dict):
        raise ValueError("installed_skill_provenance_invalid")
    repository = provenance.get("repository")
    commit = provenance.get("commit")
    skill_path = provenance.get("skill_path")
    schema_version = provenance.get("schema_version")
    if (
        isinstance(schema_version, bool)
        or not isinstance(schema_version, int)
        or schema_version != 1
        or provenance.get("owner_id") != owner_id
        or provenance.get("trust_state") != "installed_untrusted"
        or provenance.get("execution_enabled") is not False
        or not isinstance(repository, str)
        or not isinstance(commit, str)
        or not isinstance(skill_path, str)
    ):
        raise ValueError("installed_skill_provenance_owner_or_state_mismatch")
    expected_id = hashlib.sha256(
        (repository + "\0" + skill_path + "\0" + commit).encode("utf-8")
    ).hexdigest()
    if expected_id != install_id:
        raise ValueError("installed_skill_identity_mismatch")
    resources = provenance.get("resources")
    digest = provenance.get("tree_digest")
    if (
        not isinstance(resources, list) or not 1 <= len(resources) <= _MAX_RESOURCES
        or not isinstance(digest, str) or len(digest) != 64
        or any(char not in "0123456789abcdef" for char in digest)
    ):
        raise ValueError("installed_skill_resource_manifest_invalid")
    expected_paths = {_PROVENANCE}
    folded_paths = {_PROVENANCE.casefold()}
    canonical_resources = []
    folded_components: dict[str, str] = {}
    object_format = "sha1" if len(commit) == 40 else "sha256"
    if not isinstance(commit, str) or len(commit) not in {40, 64} or any(
        char not in "0123456789abcdef" for char in commit
    ):
        raise ValueError("installed_skill_commit_invalid")
    total = 0
    for item in resources:
        if not isinstance(item, dict):
            raise ValueError("installed_skill_resource_manifest_invalid")
        path, size, content_hash = item.get("path"), item.get("size"), item.get("content_sha256")
        sha = item.get("sha")
        try:
            validate_portable_relative_path(path, max_length=1024, max_depth=16)
        except (TypeError, ValueError):
            raise ValueError("installed_skill_resource_manifest_invalid") from None
        if (
            isinstance(size, bool) or not isinstance(size, int) or size < 0
            or not isinstance(content_hash, str) or len(content_hash) != 64
            or any(c not in "0123456789abcdef" for c in content_hash)
            or not isinstance(sha, str) or len(sha) != len(commit)
            or any(c not in "0123456789abcdef" for c in sha)
        ):
            raise ValueError("installed_skill_resource_manifest_invalid")
        if path in expected_paths or path.casefold() in folded_paths:
            raise ValueError("installed_skill_resource_duplicate")
        expected_paths.add(path)
        folded_paths.add(path.casefold())
        parts = path.split("/")
        for index in range(1, len(parts) + 1):
            prefix = "/".join(parts[:index])
            folded_prefix = prefix.casefold()
            previous_prefix = folded_components.setdefault(folded_prefix, prefix)
            if (previous_prefix != prefix
                    or (index < len(parts) and folded_prefix in folded_paths)):
                raise ValueError("installed_skill_resource_path_collision")
        file_path = target
        for index, part in enumerate(parts):
            file_path = file_path / part
            if file_path.is_symlink():
                raise ValueError("installed_skill_resource_missing_or_unsafe")
            if index < len(parts) - 1 and not file_path.is_dir():
                raise ValueError("installed_skill_resource_missing_or_unsafe")
        if not file_path.is_file():
            raise ValueError("installed_skill_resource_missing_or_unsafe")
        try:
            file_stat = file_path.lstat()
        except OSError:
            raise ValueError("installed_skill_resource_missing_or_unsafe") from None
        if not stat.S_ISREG(file_stat.st_mode) or file_stat.st_nlink != 1:
            raise ValueError("installed_skill_resource_hardlink_or_special_file")
        file_size = file_stat.st_size
        if size > _MAX_FILE_BYTES or total + size > _MAX_TOTAL_BYTES:
            raise ValueError("installed_skill_resource_size_limit")
        if file_size != size:
            raise ValueError("installed_skill_resource_integrity_failed")
        content = file_path.read_bytes()
        blob_header = b"blob " + str(len(content)).encode("ascii") + b"\0"
        git_digest = (
            hashlib.sha1(blob_header + content).hexdigest()
            if object_format == "sha1"
            else hashlib.sha256(blob_header + content).hexdigest()
        )
        if (
            len(content) != size or hashlib.sha256(content).hexdigest() != content_hash
            or git_digest != sha
        ):
            raise ValueError("installed_skill_resource_integrity_failed")
        total += size
        canonical_resources.append({
            "path": path, "sha": sha, "size": size, "content_sha256": content_hash,
        })
    actual_paths = {_PROVENANCE}
    tree_entries = 1
    for current, dirs, files in os.walk(target, topdown=True, followlinks=False):
        tree_entries += len(dirs) + len(files)
        if tree_entries > _MAX_TREE_ENTRIES:
            raise ValueError("installed_skill_resource_count_limit")
        current_path = Path(current)
        for name in dirs:
            candidate = current_path / name
            if candidate.is_symlink():
                raise ValueError("installed_skill_symlink_detected")
        for name in files:
            candidate = current_path / name
            if candidate.is_symlink():
                raise ValueError("installed_skill_symlink_detected")
            actual_paths.add(candidate.relative_to(target).as_posix())
    if total > _MAX_TOTAL_BYTES:
        raise ValueError("installed_skill_resource_size_limit")
    if actual_paths != expected_paths:
        raise ValueError("installed_skill_resource_set_mismatch")
    canonical_identity = {
        "repository": repository, "commit": commit, "skill_path": skill_path,
        "resources": sorted(canonical_resources, key=lambda value: value["path"]),
        "total_bytes": total,
    }
    encoded_identity = json.dumps(
        canonical_identity, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")
    if hashlib.sha256(encoded_identity).hexdigest() != digest:
        raise ValueError("installed_skill_tree_digest_mismatch")
    installed_at = provenance.get("installed_at")
    if not isinstance(installed_at, str) or not installed_at:
        raise ValueError("installed_skill_timestamp_invalid")
    return InstalledSkillRecord(
        install_id=install_id, directory=target, repository=repository,
        commit=commit, skill_path=skill_path, tree_digest=digest,
        installed_at=installed_at, resource_count=len(resources), total_bytes=total,
    )


def list_installed_skills(
    directory: str | Path, *, owner_id: str,
) -> tuple[InstalledSkillRecord, ...]:
    if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 160:
        raise ValueError("installed_skill_owner_required")
    root = _root(directory)
    if not root.exists():
        return ()
    if not root.is_dir():
        raise ValueError("installed_skill_root_unsafe")
    records = []
    with _installation_lock(root):
        for child in sorted(root.iterdir(), key=lambda item: item.name):
            if child.name.startswith(".") or child.name == _PROVENANCE:
                continue
            try:
                records.append(_record(root, child, owner_id.strip()))
            except ValueError:
                # Do not silently present corrupt, foreign-owner or unsafe content
                # as an installed skill. Surface a stable fail-closed diagnostic.
                raise ValueError("installed_skill_inventory_invalid") from None
    return tuple(records)


def get_installed_skill(
    directory: str | Path, *, owner_id: str, install_id: str,
) -> InstalledSkillRecord:
    if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 160:
        raise ValueError("installed_skill_owner_required")
    if not isinstance(install_id, str) or len(install_id) != 64 or any(
        c not in "0123456789abcdef" for c in install_id
    ):
        raise ValueError("installed_skill_id_invalid")
    root = _root(directory)
    with _installation_lock(root):
        return _record(root, root / install_id, owner_id.strip())


def uninstall_skill(
    directory: str | Path, *, owner_id: str, install_id: str, confirmed: bool,
) -> InstalledSkillRecord:
    if confirmed is not True:
        raise PermissionError("explicit_installed_skill_removal_confirmation_required")
    if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 160:
        raise ValueError("installed_skill_owner_required")
    if not isinstance(install_id, str) or len(install_id) != 64 or any(
        char not in "0123456789abcdef" for char in install_id
    ):
        raise ValueError("installed_skill_id_invalid")
    root = _root(directory)
    with _installation_lock(root):
        # Revalidate while holding the same inter-process lock as install and inventory.
        record = _record(root, root / install_id, owner_id.strip())
        tombstone = root / (".remove-" + uuid.uuid4().hex)
        os.rename(record.directory, tombstone)
        try:
            shutil.rmtree(tombstone)
        except Exception:
            # The logical removal is complete after the atomic rename. Do not
            # restore a potentially partially deleted tree; leave the hidden
            # tombstone for explicit operator cleanup instead.
            raise RuntimeError("installed_skill_removal_cleanup_pending") from None
    return record
