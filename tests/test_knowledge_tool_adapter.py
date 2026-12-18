"""Security contract tests for the request-scoped Knowledge search adapter."""
import json
import unittest

from core.tool_execution_context import ToolExecutionContext
from knowledge.tool_adapter import KnowledgeSearchToolHandler


class _Principal:
    user_id = "owner-1"
    authorization_version = 3


class _Auth:
    def __init__(self, principal=None):
        self.principal = principal
        self.calls = 0

    def resolve_session(self, token):
        self.calls += 1
        return self.principal


class _Repository:
    def __init__(self):
        self.calls = []

    def search_published(self, **kwargs):
        self.calls.append(kwargs)
        return []


class KnowledgeSearchToolHandlerTests(unittest.TestCase):
    def setUp(self):
        self.auth = _Auth(_Principal())
        self.repository = _Repository()
        self.workspaces = []
        self.handler = KnowledgeSearchToolHandler(
            self.auth,
            workspace_resolver=lambda principal: self.workspaces.append(principal) or "workspace-1",
            repository_for_workspace=lambda workspace: self.repository,
        )
        self.context = ToolExecutionContext(
            actor_id="owner-1", session_token="opaque-session-token", request_id="request-1"
        )

    def test_search_uses_only_context_identity_and_resolved_workspace(self):
        output = self.handler.invoke_with_context(
            json.dumps({"query": "deployment notes", "limit": 2}), self.context
        )
        payload = json.loads(output)
        self.assertEqual(payload["trust"], "untrusted_retrieval_evidence")
        self.assertEqual(payload["results"], [])
        self.assertEqual(payload["citation_context"]["citations"], [])
        self.assertEqual(len(self.auth.calls), 2)
        self.assertEqual(self.workspaces, [self.auth.principal])
        self.assertEqual(self.repository.calls, [{
            "session_token": "opaque-session-token",
            "workspace_id": "workspace-1",
            "query": "deployment notes",
            "limit": 2,
        }])

    def test_model_cannot_supply_workspace_or_identity(self):
        for key in ("workspace_id", "actor_id", "session_token", "source_id", "scope_id"):
            with self.subTest(key=key):
                before = len(self.repository.calls)
                output = self.handler.invoke_with_context(
                    json.dumps({"query": "notes", key: "attacker-controlled"}), self.context
                )
                self.assertEqual(output, "Protected Knowledge access denied.")
                self.assertEqual(len(self.repository.calls), before)

    def test_invalid_limits_and_duplicate_json_keys_fail_closed(self):
        for argument in (
            '{"query":"notes","limit":true}',
            '{"query":"notes","limit":6}',
            '{"query":"first","query":"second"}',
        ):
            with self.subTest(argument=argument):
                self.assertEqual(
                    self.handler.invoke_with_context(argument, self.context),
                    "Protected Knowledge access denied.",
                )
        self.assertEqual(self.repository.calls, [])

    def test_session_actor_mismatch_fails_before_workspace_resolution(self):
        self.auth.principal = type("OtherPrincipal", (), {
            "user_id": "different-owner", "authorization_version": 3
        })()
        self.assertEqual(
            self.handler.invoke_with_context('{"query":"notes"}', self.context),
            "Protected Knowledge access denied.",
        )
        self.assertEqual(self.workspaces, [])
        self.assertEqual(self.repository.calls, [])

    def test_missing_trusted_context_is_denied(self):
        self.assertEqual(
            self.handler.invoke_with_context('{"query":"notes"}', None),
            "Protected Knowledge access denied.",
        )


if __name__ == "__main__":
    unittest.main()
