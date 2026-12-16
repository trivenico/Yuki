"""Tests for the fail-closed device task handler registry."""
from dataclasses import dataclass
import unittest

from core.device_task_handlers import (
    DeviceTaskHandlerManifest,
    DeviceTaskHandlerRegistry,
)


@dataclass
class _Task:
    task_kind: str
    required_capability: str
    payload: dict


class DeviceTaskHandlerRegistryTests(unittest.TestCase):
    def setUp(self):
        self.registry = DeviceTaskHandlerRegistry()

    @staticmethod
    def _validate_workspace_payload(payload):
        workspace_id = payload.get("workspace_id")
        if (
            set(payload) != {"workspace_id"}
            or not isinstance(workspace_id, str)
            or not 1 <= len(workspace_id) <= 64
        ):
            raise ValueError("invalid_workspace_payload")

    @staticmethod
    def _manifest(**overrides):
        values = {
            "task_kind": "workspace.inspect",
            "capability": "workspace.read",
            "version": "1",
            "max_payload_bytes": 256,
            "max_result_bytes": 512,
            "validate_payload": DeviceTaskHandlerRegistryTests._validate_workspace_payload,
            "handler": lambda payload: {"workspace_id": payload["workspace_id"], "files": []},
        }
        values.update(overrides)
        return DeviceTaskHandlerManifest(**values)

    def test_registry_is_empty_and_unknown_task_is_denied(self):
        self.assertEqual(self.registry.task_kinds, ())
        with self.assertRaisesRegex(PermissionError, "not_authorized"):
            self.registry.resolve("shell.execute", "shell.run")

    def test_exact_task_and_capability_match_executes_bounded_handler(self):
        self.registry.register(self._manifest())
        result = self.registry.execute(_Task(
            "workspace.inspect", "workspace.read", {"workspace_id": "selected"},
        ))
        self.assertEqual(result.task_kind, "workspace.inspect")
        self.assertEqual(result.handler_version, "1")
        self.assertEqual(result.result, {"workspace_id": "selected", "files": []})
        self.assertLessEqual(result.result_bytes, 512)

    def test_wrong_capability_is_denied_before_handler(self):
        called = []
        self.registry.register(self._manifest(handler=lambda payload: called.append(True) or {}))
        with self.assertRaises(PermissionError):
            self.registry.execute(_Task(
                "workspace.inspect", "workspace.write", {"workspace_id": "selected"},
            ))
        self.assertEqual(called, [])

    def test_duplicate_task_kind_and_registry_overflow_are_rejected(self):
        self.registry.register(self._manifest())
        with self.assertRaisesRegex(ValueError, "duplicate_task_handler"):
            self.registry.register(self._manifest(version="2"))
        limited = DeviceTaskHandlerRegistry(max_handlers=1)
        limited.register(self._manifest())
        with self.assertRaisesRegex(ValueError, "handler_registry_limit_reached"):
            limited.register(self._manifest(task_kind="workspace.search"))

    def test_payload_schema_and_size_are_enforced_before_handler(self):
        called = []
        self.registry.register(self._manifest(handler=lambda payload: called.append(True) or {}))
        for payload in (
            {"unexpected": "field"},
            {"workspace_id": "x" * 300},
            {"workspace_id": float("nan")},
        ):
            with self.subTest(payload=str(payload)[:30]), self.assertRaises(ValueError):
                self.registry.execute(_Task("workspace.inspect", "workspace.read", payload))
        self.assertEqual(called, [])

    def test_handler_result_must_be_json_object_and_bounded(self):
        self.registry.register(self._manifest(handler=lambda payload: {"bad": float("nan")}))
        with self.assertRaisesRegex(ValueError, "result_invalid"):
            self.registry.execute(_Task(
                "workspace.inspect", "workspace.read", {"workspace_id": "selected"},
            ))
        self.registry = DeviceTaskHandlerRegistry()
        self.registry.register(self._manifest(
            handler=lambda payload: {"data": "x" * 600}, max_result_bytes=32,
        ))
        with self.assertRaisesRegex(ValueError, "result_too_large"):
            self.registry.execute(_Task(
                "workspace.inspect", "workspace.read", {"workspace_id": "selected"},
            ))

    def test_invalid_manifest_limits_and_version_are_rejected(self):
        for overrides in (
            {"version": "0"},
            {"max_payload_bytes": True},
            {"max_result_bytes": 0},
            {"task_kind": "Shell.Execute"},
        ):
            with self.subTest(overrides=overrides), self.assertRaises(ValueError):
                self.registry.register(self._manifest(**overrides))


if __name__ == "__main__":
    unittest.main()
