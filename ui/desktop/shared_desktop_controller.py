"""Compatibility bridge preserving desktop specialist workflows during chat migration.

Chat and memory consent are routed exclusively through the authenticated shared
conversation controller. Existing specialist, task, migration and backup
operations remain delegated to the existing authenticated desktop controller.
"""
from __future__ import annotations

from pathlib import Path
from threading import Condition, RLock
from typing import Any


class SharedDesktopControllerBridge:
    """Drop-in desktop controller facade with shared-runtime chat authority."""

    _SPECIALIST_METHODS = (
        "list_specialists",
        "propose_agent_plan",
        "get_agent_plan",
        "dispatch_agent_plan",
        "cancel_agent_plan",
        "list_tasks",
        "get_task",
        "task_progress",
        "approve_task",
        "cancel_task",
        "preview_migration",
        "migrate_data",
        "create_backup",
        "restore_backup",
    )

    def __init__(self, chat: Any, specialist_controller: Any, skill_catalog: Any = None) -> None:
        for name in ("respond", "list_conversations", "select_conversation", "history", "set_memory_context", "memory_context_enabled", "logout"):
            if not callable(getattr(chat, name, None)):
                raise TypeError("chat controller does not implement the shared chat contract.")
        for name in self._SPECIALIST_METHODS:
            if not callable(getattr(specialist_controller, name, None)):
                raise TypeError(f"specialist controller is missing {name}().")
        if not callable(getattr(specialist_controller, "logout", None)):
            raise TypeError("specialist controller must provide logout().")
        if skill_catalog is not None:
            for name in ("stage", "stage_pinned", "list", "get", "inspect", "compatibility", "review", "update", "remove", "enable", "disable", "revoke"):
                if not callable(getattr(skill_catalog, name, None)):
                    raise TypeError(f"skill catalog is missing {name}().")
        self._chat = chat
        self._specialists = specialist_controller
        self._skills = skill_catalog
        self._closed = False
        self._logout_complete = False
        self._logout_in_progress = False
        self._specialist_logout_complete = False
        self._chat_logout_complete = False
        self._active_specialist_operations = 0
        self._logout_condition = Condition(RLock())

    def respond(self, message: str, **kwargs: Any) -> str:
        self._ensure_open()
        try:
            return self._chat.respond(message, **kwargs)
        except PermissionError:
            self._close_after_authorization_failure()
            raise

    def list_conversations(self, *, limit: int = 50) -> Any:
        self._ensure_open()
        try:
            return self._chat.list_conversations(limit=limit)
        except PermissionError:
            self._close_after_authorization_failure()
            raise

    def select_conversation(self, conversation_id: str) -> Any:
        self._ensure_open()
        try:
            return self._chat.select_conversation(conversation_id)
        except PermissionError:
            self._close_after_authorization_failure()
            raise

    def history(self, *, limit: int = 100) -> Any:
        self._ensure_open()
        try:
            return self._chat.history(limit=limit)
        except PermissionError:
            self._close_after_authorization_failure()
            raise

    def set_memory_context(self, enabled: bool) -> None:
        self._ensure_open()
        try:
            self._chat.set_memory_context(enabled)
        except PermissionError:
            self._close_after_authorization_failure()
            raise

    def memory_context_enabled(self) -> bool:
        self._ensure_open()
        try:
            return self._chat.memory_context_enabled()
        except PermissionError:
            self._close_after_authorization_failure()
            raise

    def _specialist_call(self, name: str, *args: Any, **kwargs: Any) -> Any:
        if name not in self._SPECIALIST_METHODS:
            raise AttributeError(name)
        with self._logout_condition:
            if self._closed:
                raise RuntimeError("desktop controller bridge is closed.")
            self._active_specialist_operations += 1
        authorization_error: PermissionError | None = None
        try:
            return getattr(self._specialists, name)(*args, **kwargs)
        except PermissionError as exc:
            authorization_error = exc
        finally:
            with self._logout_condition:
                self._active_specialist_operations -= 1
                self._logout_condition.notify_all()
        # Do not invoke logout until this operation has left the active set;
        # otherwise logout would wait for the very call that is invoking it.
        if authorization_error is not None:
            self._close_after_authorization_failure()
            raise authorization_error

    def _close_after_authorization_failure(self) -> None:
        """Fail closed when either authenticated surface reports revoked access."""
        try:
            self.logout()
        except Exception as exc:
            raise RuntimeError(
                "Desktop authorization failed and session cleanup was incomplete."
            ) from exc

    def list_specialists(self) -> Any:
        return self._specialist_call("list_specialists")

    def propose_agent_plan(self, goal: str) -> Any:
        return self._specialist_call("propose_agent_plan", goal)

    def get_agent_plan(self, plan_id: str) -> Any:
        return self._specialist_call("get_agent_plan", plan_id)

    def dispatch_agent_plan(self, plan_id: str) -> Any:
        return self._specialist_call("dispatch_agent_plan", plan_id)

    def cancel_agent_plan(self, plan_id: str) -> Any:
        return self._specialist_call("cancel_agent_plan", plan_id)

    def list_tasks(self, *, state: str | None = None, limit: int = 50) -> Any:
        return self._specialist_call("list_tasks", state=state, limit=limit)

    def get_task(self, task_id: str) -> Any:
        return self._specialist_call("get_task", task_id)

    def task_progress(
        self, task_id: str, *, after_sequence: int = 0, limit: int = 50,
    ) -> Any:
        return self._specialist_call(
            "task_progress", task_id, after_sequence=after_sequence, limit=limit,
        )

    def approve_task(self, task_id: str, *, expected_version: int) -> Any:
        return self._specialist_call(
            "approve_task", task_id, expected_version=expected_version,
        )

    def cancel_task(self, task_id: str, *, expected_version: int) -> Any:
        return self._specialist_call(
            "cancel_task", task_id, expected_version=expected_version,
        )

    def preview_migration(self, source: Path, destination: Path) -> Any:
        return self._specialist_call("preview_migration", source, destination)

    def migrate_data(self, source: Path, destination: Path) -> Any:
        return self._specialist_call("migrate_data", source, destination)

    def create_backup(
        self, destination: Path, passphrase: str, *,
        include_memory_key: bool = False,
    ) -> Any:
        """Forward the explicit portable-memory export consent unchanged."""
        return self._specialist_call(
            "create_backup", destination, passphrase,
            include_memory_key=include_memory_key,
        )

    def restore_backup(
        self, backup: Path, destination: Path, passphrase: str, *,
        import_memory_key: bool = False,
    ) -> Any:
        """Forward the explicit OS-keyring import consent unchanged."""
        return self._specialist_call(
            "restore_backup", backup, destination, passphrase,
            import_memory_key=import_memory_key,
        )

    def _skill_call(self, name: str, *args: Any, **kwargs: Any) -> Any:
        if self._skills is None:
            raise RuntimeError("Authenticated desktop skill management is not configured.")
        if name not in {"stage", "stage_pinned", "list", "get", "inspect", "compatibility", "review", "update", "remove", "enable", "disable", "revoke"}:
            raise AttributeError(name)
        with self._logout_condition:
            if self._closed:
                raise RuntimeError("desktop controller bridge is closed.")
            self._active_specialist_operations += 1
        authorization_error: PermissionError | None = None
        try:
            return getattr(self._skills, name)(*args, **kwargs)
        except PermissionError as exc:
            authorization_error = exc
        finally:
            with self._logout_condition:
                self._active_specialist_operations -= 1
                self._logout_condition.notify_all()
        if authorization_error is not None:
            self._close_after_authorization_failure()
            raise authorization_error

    def add_pinned_external_skill(self, **metadata: Any) -> Any:
        return self._skill_call("stage_pinned", **metadata)

    def list_external_skills(self, *, trust_state: str | None = None) -> Any:
        return self._skill_call("list", trust_state=trust_state)

    def get_external_skill(self, skill_id: str) -> Any:
        return self._skill_call("get", skill_id)

    def inspect_external_skill(self, skill_id: str) -> Any:
        return self._skill_call("inspect", skill_id)

    def external_skill_compatibility(self, skill_id: str) -> Any:
        return self._skill_call("compatibility", skill_id)

    def stage_external_skill(self, source_file: str, **metadata: Any) -> Any:
        return self._skill_call("stage", source_file, **metadata)

    def review_external_skill(self, skill_id: str, **review: Any) -> Any:
        return self._skill_call("review", skill_id, **review)

    def update_external_skill(self, **metadata: Any) -> Any:
        return self._skill_call("update", **metadata)

    def remove_external_skill(self, skill_id: str, *, confirm: bool) -> Any:
        return self._skill_call("remove", skill_id, confirm=confirm)

    def enable_external_skill(self, skill_id: str, *, confirm: bool) -> Any:
        return self._skill_call("enable", skill_id, confirm=confirm)

    def disable_external_skill(self, skill_id: str, *, confirm: bool) -> Any:
        return self._skill_call("disable", skill_id, confirm=confirm)

    def revoke_external_skill(self, skill_id: str, *, confirm: bool) -> Any:
        return self._skill_call("revoke", skill_id, confirm=confirm)

    def revoke_memory(self) -> None:
        """Immediately invalidate account memory before queued logout cleanup begins."""
        operation = getattr(self._specialists, "invalidate_memory", None)
        if not callable(operation):
            raise RuntimeError("desktop controller cannot revoke account memory independently.")
        operation()

    def logout(self) -> bool:
        """Revoke the old authenticated controller, then close shared chat state."""
        with self._logout_condition:
            # Close the authorization gate immediately. Concurrent callers wait
            # for the active cleanup; after a failed attempt, a later caller may
            # retry instead of being blocked by a permanently closed bridge.
            self._closed = True
            while self._active_specialist_operations:
                self._logout_condition.wait()
            while self._logout_in_progress:
                self._logout_condition.wait()
            if self._logout_complete:
                return False
            self._logout_in_progress = True
        errors: list[Exception] = []
        revoked = False
        try:
            if not self._specialist_logout_complete:
                try:
                    revoked = bool(self._specialists.logout())
                    self._specialist_logout_complete = True
                except Exception as exc:
                    errors.append(exc)
            if not self._chat_logout_complete:
                try:
                    self._chat.logout()
                    self._chat_logout_complete = True
                except Exception as exc:
                    errors.append(exc)
            if errors:
                raise RuntimeError(
                    "Desktop logout could not complete every controller cleanup step."
                ) from errors[0]
            with self._logout_condition:
                self._logout_complete = True
            return revoked
        finally:
            with self._logout_condition:
                self._logout_in_progress = False
                self._logout_condition.notify_all()

    close = logout

    def _ensure_open(self) -> None:
        with self._logout_condition:
            if self._closed:
                raise RuntimeError("desktop controller bridge is closed.")
