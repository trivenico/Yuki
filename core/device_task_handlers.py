"""Fail-closed registry for explicitly reviewed paired-device task handlers.

Only handlers registered by trusted application code may execute. This module
never imports code named by a task, invokes a shell, or downloads plugins.
Registration is a policy boundary, not an OS sandbox.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import re
from typing import Any, Callable, Mapping


_NAME = re.compile(r"^[a-z][a-z0-9_.-]{0,63}$")
_CAPABILITY = re.compile(r"^[a-z][a-z0-9_.-]{0,95}$")
_VERSION = re.compile(r"^[1-9][0-9]{0,5}$")


@dataclass(frozen=True)
class DeviceTaskHandlerManifest:
    task_kind: str
    capability: str
    version: str
    max_payload_bytes: int
    max_result_bytes: int
    validate_payload: Callable[[Mapping[str, Any]], None]
    handler: Callable[[Mapping[str, Any]], Mapping[str, Any]]


@dataclass(frozen=True)
class DeviceTaskExecution:
    task_kind: str
    handler_version: str
    result: dict[str, Any]
    result_bytes: int


class DeviceTaskHandlerRegistry:
    """Exact task-kind/capability registry; empty by default and deny-by-default."""

    def __init__(self, *, max_handlers: int = 64):
        if type(max_handlers) is not int or not 1 <= max_handlers <= 1024:
            raise ValueError("invalid_max_handlers")
        self._max_handlers = max_handlers
        self._manifests: dict[str, DeviceTaskHandlerManifest] = {}

    @property
    def task_kinds(self) -> tuple[str, ...]:
        return tuple(sorted(self._manifests))

    def register(self, manifest: DeviceTaskHandlerManifest) -> None:
        if not isinstance(manifest, DeviceTaskHandlerManifest):
            raise TypeError("manifest_must_be_DeviceTaskHandlerManifest")
        if not isinstance(manifest.task_kind, str) or not _NAME.fullmatch(manifest.task_kind):
            raise ValueError("invalid_task_kind")
        if not isinstance(manifest.capability, str) or not _CAPABILITY.fullmatch(manifest.capability):
            raise ValueError("invalid_capability")
        if not isinstance(manifest.version, str) or not _VERSION.fullmatch(manifest.version):
            raise ValueError("invalid_handler_version")
        for field, value in (
            ("max_payload_bytes", manifest.max_payload_bytes),
            ("max_result_bytes", manifest.max_result_bytes),
        ):
            if type(value) is not int or not 1 <= value <= 1_000_000:
                raise ValueError("invalid_" + field)
        if not callable(manifest.validate_payload) or not callable(manifest.handler):
            raise TypeError("handler_and_validator_must_be_callable")
        if manifest.task_kind in self._manifests:
            raise ValueError("duplicate_task_handler")
        if len(self._manifests) >= self._max_handlers:
            raise ValueError("handler_registry_limit_reached")
        self._manifests[manifest.task_kind] = manifest

    def resolve(self, task_kind: str, capability: str) -> DeviceTaskHandlerManifest:
        manifest = self._manifests.get(task_kind)
        if manifest is None or manifest.capability != capability:
            raise PermissionError("device_task_handler_not_authorized")
        return manifest

    def execute(self, task: Any) -> DeviceTaskExecution:
        """Validate and invoke one registered handler; caller owns OS isolation."""
        task_kind = getattr(task, "task_kind", None)
        capability = getattr(task, "required_capability", None)
        manifest = self.resolve(task_kind, capability)
        payload = getattr(task, "payload", None)
        if not isinstance(payload, dict):
            raise ValueError("device_task_payload_must_be_object")
        try:
            encoded = json.dumps(
                payload, sort_keys=True, separators=(",", ":"),
                ensure_ascii=False, allow_nan=False,
            ).encode("utf-8")
        except (TypeError, ValueError, UnicodeError) as exc:
            raise ValueError("device_task_payload_invalid") from exc
        if len(encoded) > manifest.max_payload_bytes:
            raise ValueError("device_task_payload_too_large")
        manifest.validate_payload(payload)
        result = manifest.handler(payload)
        if not isinstance(result, Mapping):
            raise ValueError("device_task_result_must_be_object")
        try:
            safe_result = json.loads(json.dumps(
                dict(result), sort_keys=True, separators=(",", ":"),
                ensure_ascii=False, allow_nan=False,
            ))
            result_bytes = len(json.dumps(
                safe_result, sort_keys=True, separators=(",", ":"),
                ensure_ascii=False, allow_nan=False,
            ).encode("utf-8"))
        except (TypeError, ValueError, UnicodeError) as exc:
            raise ValueError("device_task_result_invalid") from exc
        if result_bytes > manifest.max_result_bytes:
            raise ValueError("device_task_result_too_large")
        return DeviceTaskExecution(
            task_kind=manifest.task_kind,
            handler_version=manifest.version,
            result=safe_result,
            result_bytes=result_bytes,
        )
