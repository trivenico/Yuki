"""Authenticated, owner-scoped desktop facade for external skill metadata.

The actor is taken only from the trusted desktop identity/session pair. This
facade never imports or executes skill instructions.
"""
from __future__ import annotations

from typing import Any
from pathlib import Path
from tempfile import TemporaryDirectory

from core.external_skill_catalog import ExternalSkillCatalog
from core.github_skill_importer import fetch_pinned_skill
from core.portable_paths import data_root


class AuthenticatedDesktopSkillCatalog:
    """Revalidate the live desktop session before every catalog operation."""

    def __init__(self, *, identity: Any, sessions: Any, catalog_factory: Any = ExternalSkillCatalog):
        actor_id = getattr(identity, "actor_id", None)
        if (
            not isinstance(actor_id, str) or not actor_id.strip()
            or actor_id != actor_id.strip() or len(actor_id) > 128
            or any(ord(char) < 32 or ord(char) == 127 for char in actor_id)
        ):
            raise ValueError("authenticated_desktop_actor_required")
        if not callable(getattr(sessions, "current_identity", None)):
            raise TypeError("sessions must provide current_identity()")
        try:
            current = sessions.current_identity()
        except Exception as exc:
            raise PermissionError("desktop_session_could_not_be_verified") from exc
        if current != identity:
            raise PermissionError("desktop_session_not_authenticated")
        if not callable(catalog_factory):
            raise TypeError("catalog_factory must be callable")
        self._identity = identity
        self._sessions = sessions
        self._catalog = catalog_factory(data_root() / "external_skill_catalog", owner_id=actor_id)

    @property
    def owner_id(self) -> str:
        """Return the actor bound at construction; never accept an owner from UI input."""
        return self._identity.actor_id

    def _require_live(self) -> str:
        try:
            current = self._sessions.current_identity()
        except Exception as exc:
            raise PermissionError("desktop_session_could_not_be_verified") from exc
        if current != self._identity:
            raise PermissionError("desktop_session_expired")
        return self._identity.actor_id

    @staticmethod
    def _metadata(record: dict[str, Any]) -> dict[str, Any]:
        return {key: value for key, value in record.items() if key != "instructions"}

    def stage(self, source_file: str, *, skill_id: str, repository: str,
              source_path: str, commit: str, license_id: str = "UNKNOWN") -> dict[str, Any]:
        actor = self._require_live()
        record = self._catalog.stage(
            source_file, skill_id=skill_id, repository=repository,
            source_path=source_path, commit=commit, license_id=license_id,
            actor=actor,
        )
        self._require_live()
        return self._metadata(record)

    def stage_pinned(self, *, skill_id: str, repository: str, source_path: str,
                     commit: str, license_id: str = "UNKNOWN") -> dict[str, Any]:
        """Fetch a verified immutable GitHub skill into quarantine for this owner."""
        actor = self._require_live()
        if not isinstance(repository, str) or repository.count("/") != 1:
            raise ValueError("github_repository_must_be_OWNER_REPO")
        owner, repo = repository.split("/", 1)
        provenance, raw = fetch_pinned_skill(owner, repo, commit, source_path)
        # The network operation may outlive the login session. Revalidate the
        # same authenticated identity immediately before any catalog mutation.
        if self._require_live() != actor:
            raise PermissionError("desktop_session_owner_changed")
        with TemporaryDirectory(prefix="yuki-pinned-skill-") as temporary:
            verified_path = Path(temporary) / "SKILL.md"
            verified_path.write_bytes(raw)
            record = self._catalog.stage(
                str(verified_path), skill_id=skill_id,
                repository=provenance["repository"],
                source_path=provenance["path"], commit=provenance["commit"],
                license_id=license_id, actor=actor,
            )
        self._require_live()
        return self._metadata(record)

    def list(self, *, trust_state: str | None = None) -> list[dict[str, Any]]:
        self._require_live()
        records = self._catalog.list(trust_state=trust_state)
        self._require_live()
        return [self._metadata(record) for record in records]

    def get(self, skill_id: str) -> dict[str, Any]:
        self._require_live()
        record = self._catalog.get(skill_id)
        self._require_live()
        return self._metadata(record)

    def inspect(self, skill_id: str) -> dict[str, Any]:
        """Return owner-scoped skill metadata without exposing imported instructions."""
        return self.get(skill_id)

    def compatibility(self, skill_id: str) -> dict[str, Any]:
        """Assess declared dependencies without executing or installing skill code."""
        self._require_live()
        record = self._catalog.get(skill_id)
        from core.skill_compatibility import build_skill_compatibility_report
        report = build_skill_compatibility_report(record)
        report["skill_id"] = record["skill_id"]
        source = record.get("source")
        if isinstance(source, dict):
            report["content_sha256"] = source.get("content_sha256")
            report["source"] = {
                "repository": source.get("repository"),
                "path": source.get("path"),
                "commit": source.get("commit"),
            }
        report["trust_state"] = record.get("trust_state")
        report["execution_enabled"] = False
        self._require_live()
        return report

    def review(self, skill_id: str, *, security_reviewed: bool,
               license_reviewed: bool, note: str, confirm: bool) -> dict[str, Any]:
        actor = self._require_live()
        record = self._catalog.review(
            skill_id, reviewer=actor, security_reviewed=security_reviewed,
            license_reviewed=license_reviewed, note=note, confirm=confirm,
        )
        self._require_live()
        return self._metadata(record)

    def enable(self, skill_id: str, *, confirm: bool) -> dict[str, Any]:
        actor = self._require_live()
        record = self._catalog.enable(skill_id, actor=actor, confirm=confirm)
        self._require_live()
        return self._metadata(record)

    def disable(self, skill_id: str, *, confirm: bool) -> dict[str, Any]:
        actor = self._require_live()
        record = self._catalog.disable(skill_id, actor=actor, confirm=confirm)
        self._require_live()
        return self._metadata(record)

    def update(self, *, skill_id: str, repository: str,
               source_path: str, commit: str, license_id: str = "UNKNOWN",
               confirm: bool = False) -> dict[str, Any]:
        actor = self._require_live()
        if not isinstance(repository, str) or repository.count("/") != 1:
            raise ValueError("github_repository_must_be_OWNER_REPO")
        owner, repo = repository.split("/", 1)
        provenance, raw = fetch_pinned_skill(
            owner, repo, commit, source_path,
        )
        # Network retrieval may outlive the desktop session; revalidate before
        # writing the fetched bytes into the authenticated owner's catalog.
        if self._require_live() != actor:
            raise PermissionError("desktop_session_owner_changed")
        # The catalog accepts a path-based staging interface. Materialize only
        # the already-verified SKILL.md bytes into a private temporary file;
        # never trust the desktop-selected file as evidence for a Git commit.
        with TemporaryDirectory(prefix="yuki-pinned-skill-") as temporary:
            verified_path = Path(temporary) / "SKILL.md"
            verified_path.write_bytes(raw)
            record = self._catalog.update(
                str(verified_path), skill_id=skill_id,
                repository=provenance["repository"],
                source_path=provenance["path"],
                commit=provenance["commit"], license_id=license_id,
                confirm=confirm, actor=actor,
            )
        self._require_live()
        return self._metadata(record)

    def remove(self, skill_id: str, *, confirm: bool) -> dict[str, Any]:
        actor = self._require_live()
        record = self._catalog.remove(skill_id, actor=actor, confirm=confirm)
        self._require_live()
        return self._metadata(record)

    def revoke(self, skill_id: str, *, confirm: bool) -> dict[str, Any]:
        actor = self._require_live()
        record = self._catalog.revoke(skill_id, actor=actor, confirm=confirm)
        self._require_live()
        return self._metadata(record)
