import unittest

from core.authorization import AuthorizationDecision, Principal
from core.authorization_gateway import AuthorizationGateway
from providers.authorized_agent_adapter import AuthorizedProviderAgentAdapter


class Policy:
    def __init__(self, allowed=True):
        self.allowed = allowed
        self.requests = []

    def authorize(self, request):
        self.requests.append(request)
        return AuthorizationDecision(self.allowed, "decision-1", "revision-1",
                                     "allowed" if self.allowed else "denied")


class Provider:
    model = "model-a"
    base_url = "https://provider.example"

    def __init__(self):
        self.calls = []

    def generate_chat(self, **kwargs):
        self.calls.append(kwargs)
        return {"text": "answer", "tool_calls": {"tool_calls": []}}

    def generate_chat_stream(self, **kwargs):
        self.calls.append(kwargs)
        return iter([{"type": "response", "response": {
            "text": "answer", "tool_calls": {"tool_calls": []},
        }}])


class AuthorizedProviderAgentAdapterTests(unittest.TestCase):
    def setUp(self):
        self.provider = Provider()
        self.policy = Policy()
        self.events = []
        self.gateway = AuthorizationGateway(
            self.policy, audit=lambda request, decision: self.events.append((request, decision)),
        )
        self.principal = Principal("alice", "human", tenant_id="tenant-1")

    def test_authorizes_exact_provider_request_before_generation(self):
        adapter = AuthorizedProviderAgentAdapter(
            self.provider, authorization_gateway=self.gateway,
            principal=self.principal, provider_name="example",
            task_id="task-1", policy_revision="revision-1",
        )
        result = adapter(
            messages=[{"role": "user", "content": "private prompt"}],
            tools=[], tool_choice="auto",
        )
        self.assertEqual(result["text"], "answer")
        self.assertEqual(len(self.provider.calls), 1)
        request = self.policy.requests[0]
        self.assertEqual(request.action, "inference:invoke")
        self.assertTrue(request.resource.startswith("inference:sha256:"))
        self.assertNotIn("private prompt", request.resource)
        self.assertEqual(request.task_id, "task-1")
        self.assertEqual(request.expected_policy_revision, "revision-1")

    def test_denial_and_audit_failure_prevent_provider_call(self):
        denied = AuthorizedProviderAgentAdapter(
            self.provider, authorization_gateway=AuthorizationGateway(
                Policy(False), audit=lambda *_: None,
            ), principal=self.principal, policy_revision="revision-1",
        )
        with self.assertRaises(PermissionError):
            denied(messages=[{"role": "user", "content": "hello"}], tools=[])
        self.assertEqual(self.provider.calls, [])

        failed_audit = AuthorizedProviderAgentAdapter(
            self.provider, authorization_gateway=AuthorizationGateway(
                Policy(), audit=lambda *_: False,
            ), principal=self.principal, policy_revision="revision-1",
        )
        with self.assertRaises(PermissionError):
            failed_audit(messages=[{"role": "user", "content": "hello"}], tools=[])
        self.assertEqual(self.provider.calls, [])

    def test_streaming_is_authorized_before_provider_stream_creation(self):
        adapter = AuthorizedProviderAgentAdapter(
            self.provider, authorization_gateway=self.gateway,
            principal=self.principal, policy_revision="revision-1",
        )
        stream = adapter.stream_model(
            messages=[{"role": "user", "content": "hello"}], tools=[],
        )
        self.assertEqual(next(iter(stream))["type"], "response")
        self.assertEqual(len(self.provider.calls), 1)
        self.assertEqual(self.policy.requests[0].action, "inference:invoke")

    def test_model_identity_change_is_rejected(self):
        adapter = AuthorizedProviderAgentAdapter(
            self.provider, authorization_gateway=self.gateway,
            principal=self.principal, policy_revision="revision-1",
        )
        self.provider.model = "model-b"
        with self.assertRaisesRegex(RuntimeError, "provider_model_identity_changed"):
            adapter(messages=[{"role": "user", "content": "hello"}], tools=[])
        self.assertEqual(self.provider.calls, [])


if __name__ == "__main__":
    unittest.main()
