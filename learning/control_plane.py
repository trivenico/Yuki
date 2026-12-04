"""Durable owner-controlled pause switch for background learning execution."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Callable

from core.json_file_store import atomic_write_json, file_lock

_SCHEMA_VERSION = 1
_MAX_CONTROL_BYTES = 64_000


class LearningControlError(ValueError):
    """Learning control state or authorization is invalid."""


class LearningControlPlane:
    """Persist a fail-closed pause state; only an authorized owner may resume."""

    def __init__(self, path: str | Path, *, authorize: Callable[[str, str], bool]):
        if not callable(authorize):
            raise TypeError("a trusted learning-control authorization callback is required")
        self.path = Path(path).expanduser()
        self.authorize = authorize

    def _read_unlocked(self) -> dict:
        try:
            if self.path.stat().st_size > _MAX_CONTROL_BYTES:
                raise LearningControlError("learning control state exceeds its size limit")
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {"schema_version": _SCHEMA_VERSION, "paused": True, "updated_by": None}
        except (OSError, ValueError) as exc:
            raise LearningControlError("learning control state cannot be read") from exc
        if (not isinstance(data, dict) or set(data) != {"schema_version", "paused", "updated_by"}
                or data.get("schema_version") != _SCHEMA_VERSION
                or type(data.get("paused")) is not bool
                or (data.get("updated_by") is not None and
                    (not isinstance(data["updated_by"], str) or not data["updated_by"].strip()
                     or len(data["updated_by"]) > 200))):
            raise LearningControlError("learning control state is malformed")
        return data

    def _allowed(self, actor_id: str, action: str) -> bool:
        if not isinstance(actor_id, str) or not actor_id.strip() or len(actor_id) > 200 or "\x00" in actor_id:
            return False
        try:
            return self.authorize(actor_id.strip(), action) is True
        except Exception:
            return False

    def is_paused(self) -> bool:
        """Return true on missing or unreadable state; never fail open."""
        try:
            with file_lock(self.path):
                return self._read_unlocked()["paused"]
        except Exception:
            return True

    def authorize_action(self, *, actor_id: str, action: str) -> None:
        """Authorize one allow-listed owner action without exposing policy internals."""
        if action not in {"learning:read", "learning:pause", "learning:resume", "learning:dismiss"}:
            raise LearningControlError("unsupported learning control action")
        if not self._allowed(actor_id, action):
            raise PermissionError("learning control action is not authorized")

    def status(self, *, actor_id: str) -> dict:
        self.authorize_action(actor_id=actor_id, action="learning:read")
        with file_lock(self.path):
            data = self._read_unlocked()
        return {"paused": data["paused"], "updated_by": data["updated_by"]}

    def pause(self, *, actor_id: str) -> dict:
        return self._set(actor_id=actor_id, paused=True)

    def resume(self, *, actor_id: str) -> dict:
        return self._set(actor_id=actor_id, paused=False)

    def _set(self, *, actor_id: str, paused: bool) -> dict:
        action = "learning:pause" if paused else "learning:resume"
        self.authorize_action(actor_id=actor_id, action=action)
        with file_lock(self.path):
            data = {"schema_version": _SCHEMA_VERSION, "paused": paused,
                    "updated_by": actor_id.strip()}
            atomic_write_json(self.path, data)
        return {"paused": paused, "updated_by": actor_id.strip()}