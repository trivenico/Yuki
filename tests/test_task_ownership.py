"""Tests for the trusted task owner context boundary."""
from __future__ import annotations

import unittest

from automation.task_ownership import (
    TaskOwnerContext,
    TaskOwnershipError,
    resolve_task_owner_context,
)


class TaskOwnerContextTests(unittest.TestCase):
    def test_resolves_immutable_tenant_and_principal(self):
        expected = TaskOwnerContext("tenant-a", "user-123")
        result = resolve_task_owner_context(
            object(), resolver=lambda _request: expected,
        )
        self.assertIs(result, expected)
        with self.assertRaises(AttributeError):
            result.tenant_id = "tenant-b"

    def test_does_not_accept_request_body_mapping_as_identity(self):
        supplied = {"tenant_id": "tenant-a", "owner_principal_id": "user-123"}
        with self.assertRaises(TaskOwnershipError):
            resolve_task_owner_context(
                supplied, resolver=lambda request: request,
            )

    def test_rejects_actor_id_or_username_fallback(self):
        for value in ("alice", {"user_id": "alice"}, None):
            with self.subTest(value=value):
                with self.assertRaises(TaskOwnershipError):
                    resolve_task_owner_context(
                        value, resolver=lambda request: request,
                    )

    def test_resolver_failure_fails_closed(self):
        def fail(_request):
            raise RuntimeError("identity backend unavailable")

        with self.assertRaises(TaskOwnershipError):
            resolve_task_owner_context("verified-session", resolver=fail)

    def test_missing_context_and_resolver_are_rejected(self):
        with self.assertRaises(TaskOwnershipError):
            resolve_task_owner_context(None, resolver=lambda _request: TaskOwnerContext("t", "u"))
        with self.assertRaises(TypeError):
            resolve_task_owner_context("session", resolver=None)

    def test_wrong_resolver_result_type_is_rejected(self):
        with self.assertRaises(TaskOwnershipError):
            resolve_task_owner_context(
                "session", resolver=lambda _request: ("tenant-a", "user-123"),
            )

    def test_invalid_identifiers_are_rejected(self):
        invalid = ("", " padded ", "x" * 201, "bad\x00id")
        for value in invalid:
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    TaskOwnerContext(value, "user-123")
                with self.assertRaises(ValueError):
                    TaskOwnerContext("tenant-a", value)


if __name__ == "__main__":
    unittest.main()
