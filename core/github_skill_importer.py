"""Pinned, public GitHub Agent Skill importer.

Fetches one non-executable SKILL.md plus bounded, selected regular dependency
manifest blobs from the same immutable Git tree. Every fetched blob's size and
Git object digest are checked before catalog staging. No repository code is
cloned or executed, and no dependency is installed.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

from core.skill_packs import MAX_PACK_BYTES, read_skill_pack_bytes
from core.skill_manifest_inspector import inspect_dependency_manifests

_OWNER_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?$")
_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]{1,100}$")
_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_MAX_JSON_BYTES = 2 * 1024 * 1024
_API_ROOT = "https://api.github.com"


class _GitHubRedirectGuard(urllib.request.HTTPRedirectHandler):
    """Never follow an API redirect to an untrusted host or scheme."""

    def redirect_request(self, request, response, code, message, headers, new_url):
        parsed = urllib.parse.urlsplit(new_url)
        if parsed.scheme != "https" or parsed.hostname != "api.github.com" or parsed.port not in (None, 443):
            raise ValueError("github_api_redirect_rejected")
        return super().redirect_request(request, response, code, message, headers, new_url)


def _fetch_json(url: str) -> dict[str, Any]:
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "Yuki-Skill-Importer",
        },
        method="GET",
    )
    opener = urllib.request.build_opener(_GitHubRedirectGuard())
    try:
        with opener.open(request, timeout=10) as response:
            raw = response.read(_MAX_JSON_BYTES + 1)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise ValueError("github_skill_fetch_failed") from exc
    if len(raw) > _MAX_JSON_BYTES:
        raise ValueError("github_api_response_too_large")
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("github_api_invalid_json") from exc
    if not isinstance(value, dict):
        raise ValueError("github_api_invalid_response")
    return value



def _fetch_verified_blob(fetch: Callable[[str], dict[str, Any]], root: str, blob_sha: str, size: int, *, max_bytes: int) -> bytes:
    """Fetch one immutable Git blob and verify its identity, size and digest."""
    if not isinstance(blob_sha, str) or not _SHA_RE.fullmatch(blob_sha):
        raise ValueError("github_dependency_blob_identity_invalid")
    if type(size) is not int or size < 1 or size > max_bytes:
        raise ValueError("github_dependency_blob_size_invalid")
    blob = fetch(f"{root}/git/blobs/{blob_sha}")
    if not isinstance(blob, dict) or blob.get("sha") != blob_sha or blob.get("encoding") != "base64" or blob.get("size") != size:
        raise ValueError("github_dependency_blob_metadata_mismatch")
    encoded = blob.get("content")
    if not isinstance(encoded, str) or len(encoded) > ((max_bytes + 2) // 3) * 4 + 16:
        raise ValueError("github_dependency_blob_content_invalid")
    try:
        raw = base64.b64decode("".join(encoded.split()), validate=True)
    except (ValueError, TypeError) as exc:
        raise ValueError("github_dependency_blob_base64_invalid") from exc
    if len(raw) != size:
        raise ValueError("github_dependency_blob_size_mismatch")
    digest = hashlib.sha1(b"blob " + str(len(raw)).encode("ascii") + b"\0" + raw).hexdigest()
    if digest != blob_sha:
        raise ValueError("github_dependency_blob_digest_mismatch")
    return raw


def fetch_pinned_skill(
    owner: str,
    repository: str,
    commit: str,
    source_path: str,
    *,
    fetch_json: Callable[[str], dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], bytes]:
    """Fetch and validate one SKILL.md at an immutable public Git commit."""
    if not isinstance(owner, str) or not _OWNER_RE.fullmatch(owner):
        raise ValueError("invalid_github_owner")
    if not isinstance(repository, str) or not _REPO_RE.fullmatch(repository) or repository in {".", ".."}:
        raise ValueError("invalid_github_repository")
    if not isinstance(commit, str) or not _SHA_RE.fullmatch(commit):
        raise ValueError("immutable_git_sha_required")
    if not isinstance(source_path, str) or not source_path or len(source_path) > 500:
        raise ValueError("invalid_skill_source_path")
    if source_path.startswith("/") or "\\" in source_path or any(
        part in {"", ".", ".."} for part in source_path.split("/")
    ):
        raise ValueError("unsafe_skill_source_path")
    if source_path.rsplit("/", 1)[-1] != "SKILL.md":
        raise ValueError("only_skill_md_can_be_imported")

    fetch = fetch_json or _fetch_json
    root = f"{_API_ROOT}/repos/{urllib.parse.quote(owner, safe='')}/{urllib.parse.quote(repository, safe='')}"
    pinned = commit.lower()
    commit_data = fetch(f"{root}/commits/{pinned}")
    if not isinstance(commit_data, dict) or str(commit_data.get("sha", "")).lower() != pinned:
        raise ValueError("github_commit_identity_mismatch")
    tree = commit_data.get("commit", {}).get("tree", {}) if isinstance(commit_data.get("commit"), dict) else {}
    tree_sha = tree.get("sha") if isinstance(tree, dict) else None
    if not isinstance(tree_sha, str) or not _SHA_RE.fullmatch(tree_sha):
        raise ValueError("github_commit_tree_missing")
    tree_data = fetch(f"{root}/git/trees/{tree_sha}?recursive=1")
    entries = tree_data.get("tree") if isinstance(tree_data, dict) else None
    if not isinstance(entries, list) or tree_data.get("truncated") is True:
        raise ValueError("github_tree_missing_or_truncated")
    skill_directory = source_path.rsplit("/", 1)[0] if "/" in source_path else ""
    prefix = skill_directory + "/" if skill_directory else ""
    manifest_names = {
        "pyproject.toml", "requirements.txt", "setup.cfg", "setup.py",
        "Pipfile", "Pipfile.lock", "poetry.lock", "uv.lock",
        "environment.yml", "environment.yaml", "package.json",
        "package-lock.json", "pnpm-lock.yaml", "yarn.lock",
        "Cargo.toml", "Cargo.lock", "go.mod", "go.sum",
        "Gemfile", "Gemfile.lock", "composer.json", "pom.xml",
        "build.gradle", "build.gradle.kts", "gradle.properties",
    }
    dependency_manifests = sorted({
        path for item in entries if isinstance(item, dict)
        for path in [item.get("path")]
        if isinstance(path, str) and path.startswith(prefix)
        and path[len(prefix):] != ""
        and item.get("type") == "blob" and item.get("mode") == "100644"
        and (path.rsplit("/", 1)[-1] in manifest_names
             or (path.rsplit("/", 1)[-1].startswith("requirements-")
                 and path.rsplit("/", 1)[-1].endswith(".txt")))
    })
    manifest_assessment = inspect_dependency_manifests(
        entries,
        skill_directory=skill_directory,
        fetch_blob=lambda sha, size: _fetch_verified_blob(
            fetch, root, sha, size, max_bytes=256 * 1024,
        ),
    )
    dependency_manifest_inventory = {
        "status": manifest_assessment["status"],
        "paths": dependency_manifests[:64],
        "truncated": len(dependency_manifests) > 64,
        "detail": (
            "Potential dependency manifests were found; the bounded inspection is partial or unresolved."
            if dependency_manifests else
            "No recognized top-level dependency manifest was found; undeclared or embedded requirements may still exist."
        ),
        "assessment": manifest_assessment,
    }
    unsupported_tree_entries = sorted({
        item.get("path") for item in entries
        if isinstance(item, dict) and isinstance(item.get("path"), str)
        and item["path"].startswith(prefix)
        and (item.get("mode") == "100755" or item.get("mode") == "120000")
    })
    matches = [entry for entry in entries if isinstance(entry, dict) and entry.get("path") == source_path]
    if len(matches) != 1:
        raise ValueError("github_skill_path_not_unique")
    entry = matches[0]
    if entry.get("type") != "blob" or entry.get("mode") != "100644":
        raise ValueError("github_skill_must_be_non_executable_regular_blob")
    blob_sha = entry.get("sha")
    size = entry.get("size")
    if not isinstance(blob_sha, str) or not _SHA_RE.fullmatch(blob_sha):
        raise ValueError("github_skill_blob_identity_invalid")
    if type(size) is not int or size < 1 or size > MAX_PACK_BYTES:
        raise ValueError("github_skill_blob_size_invalid")
    blob = fetch(f"{root}/git/blobs/{blob_sha}")
    if not isinstance(blob, dict):
        raise ValueError("github_skill_blob_response_invalid")
    if blob.get("sha") != blob_sha or blob.get("encoding") != "base64" or blob.get("size") != size:
        raise ValueError("github_skill_blob_metadata_mismatch")
    encoded = blob.get("content")
    if not isinstance(encoded, str) or len(encoded) > ((MAX_PACK_BYTES + 2) // 3) * 4 + 16:
        raise ValueError("github_skill_blob_content_invalid")
    try:
        raw = base64.b64decode("".join(encoded.split()), validate=True)
    except (ValueError, TypeError) as exc:
        raise ValueError("github_skill_blob_base64_invalid") from exc
    if len(raw) != size:
        raise ValueError("github_skill_blob_size_mismatch")
    calculated = hashlib.sha1(b"blob " + str(len(raw)).encode("ascii") + b"\0" + raw).hexdigest()
    if calculated != blob_sha:
        raise ValueError("github_skill_blob_digest_mismatch")
    pack = read_skill_pack_bytes(raw, "SKILL.md")
    provenance = {
        "repository": f"{owner}/{repository}",
        "path": source_path,
        "commit": pinned,
        "tree_sha": tree_sha,
        "blob_sha": blob_sha,
        "content_sha256": hashlib.sha256(raw).hexdigest(),
        "verification": "github_api_pinned_git_object",
        "dependency_manifest_inventory": dependency_manifest_inventory,
        "unsupported_tree_entries": unsupported_tree_entries[:64],
        "unsupported_tree_entries_truncated": len(unsupported_tree_entries) > 64,
    }
    return provenance | {"pack": pack}, raw
