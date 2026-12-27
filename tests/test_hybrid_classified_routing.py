import hashlib
import tempfile
import unittest
from pathlib import Path

from core.authorization import AuthorizationDecision, Principal
from core.authorization_gateway import AuthorizationGateway
from core.cloud_consent_store import CloudConsentAuthorizationPolicy, SQLiteCloudConsentStore
from providers.hybrid import HybridProvider


class FakeProvider:
    def __init__(self, name, available=True):
        self.name = name
        self.available = available
        self.calls = []
        self.model = name + "-model"
        self.base_url = "https://" + name + ".example/v1"

    def is_available(self):
        return self.available

    def generate(self, prompt):
        self.calls.append(prompt)
        return f"{self.name}:{prompt}"


class FakePolicy:
    def __init__(self, allowed=True):
        self.allowed = allowed
        self.requests = []

    def authorize(self, request):
        self.requests.append(request)
        return AuthorizationDecision(
            self.allowed, "decision-1", "policy-v1",
            "allowed" if self.allowed else "denied",
        )


class HybridClassifiedRoutingTests(unittest.TestCase):
    def setUp(self):
        self.local = FakeProvider("local")
        self.cloud = FakeProvider("cloud")
        self.audit_events = []
        self.policy = FakePolicy()
        self.gateway = AuthorizationGateway(
            self.policy,
            audit=lambda request, decision: self.audit_events.append((request, decision)),
        )
        self.principal = Principal(
            principal_id="owner-1", kind="human",
            permissions=frozenset({"provider:cloud_generate"}),
        )
        self.provider = HybridProvider(
            self.local, self.cloud, cloud_tasks=["summarize"],
            cloud_authorization_gateway=self.gateway,
            cloud_principal=self.principal,
            cloud_policy_revision="policy-v1",
        )

    def test_public_allowlisted_task_requires_audited_request_bound_authorization(self):
        result = self.provider.generate_classified(
            "summarize", "hello", data_classification="public",
            cloud_consent=True, cloud_consent_id="consent-opaque-1",
        )
        self.assertEqual(result, "cloud:hello")
        self.assertEqual(self.local.calls, [])
        self.assertEqual(self.cloud.calls, ["hello"])
        request = self.policy.requests[0]
        self.assertEqual(request.principal, self.principal)
        self.assertEqual(request.action, "provider:cloud_generate")
        self.assertEqual(request.task_id, "summarize")
        self.assertEqual(request.expected_policy_revision, "policy-v1")
        self.assertEqual(request.approval_id, "consent-opaque-1")
        self.assertIn("cloud:class:public:", request.resource)
        self.assertIn(hashlib.sha256(b"hello").hexdigest(), request.resource)
        self.assertIn(
            hashlib.sha256(
                HybridProvider._cloud_provider_identity(self.cloud).encode("utf-8")
            ).hexdigest(),
            request.resource,
        )
        self.assertEqual(len(self.audit_events), 1)
        self.assertIs(self.audit_events[0][0], request)


    def test_real_single_use_consent_store_guards_actual_cloud_dispatch(self):
        with tempfile.TemporaryDirectory() as directory:
            store = SQLiteCloudConsentStore(str(Path(directory) / "consent.sqlite3"))
            prompt = "hello"
            destination = hashlib.sha256(
                HybridProvider._cloud_provider_identity(self.cloud).encode("utf-8")
            ).hexdigest()
            token = store.issue(
                owner_id="owner-1", task_id="summarize", classification="public",
                prompt_digest=hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
                destination_digest=destination, ttl_seconds=120,
            )
            policy = CloudConsentAuthorizationPolicy(self.policy, store)
            gateway = AuthorizationGateway(
                policy, audit=lambda request, decision: self.audit_events.append((request, decision))
            )
            provider = HybridProvider(
                self.local, self.cloud, cloud_tasks=["summarize"],
                cloud_authorization_gateway=gateway, cloud_principal=self.principal,
                cloud_policy_revision="policy-v1",
            )
            self.assertEqual(provider.generate_classified(
                "summarize", prompt, data_classification="public",
                cloud_consent=True, cloud_consent_id=token,
            ), "cloud:hello")
            with self.assertRaisesRegex(PermissionError, "trusted_cloud_authorization_denied"):
                provider.generate_classified(
                    "summarize", prompt, data_classification="public",
                    cloud_consent=True, cloud_consent_id=token,
                )
            self.assertEqual(self.cloud.calls, ["hello"])
            self.assertEqual(len(self.audit_events), 2)
            self.assertFalse(self.audit_events[1][1].allowed)

    def test_cloud_dispatch_requires_opaque_consent_reference(self):
        with self.assertRaisesRegex(PermissionError, "trusted_cloud_consent_reference_required"):
            self.provider.generate_classified(
                "summarize", "hello", data_classification="public",
                cloud_consent=True,
            )
        self.assertEqual(self.cloud.calls, [])
        self.assertEqual(self.policy.requests, [])

    def test_caller_supplied_public_and_consent_cannot_authorize_without_gateway(self):
        provider = HybridProvider(self.local, self.cloud, cloud_tasks=["summarize"])
        with self.assertRaisesRegex(PermissionError, "trusted_cloud_authorization_unavailable"):
            provider.generate_classified(
                "summarize", "hello", data_classification="public", cloud_consent=True,
                cloud_consent_id="consent-opaque-1",
            )
        self.assertEqual(self.cloud.calls, [])
        self.assertEqual(self.local.calls, [])

    def test_gateway_policy_denial_never_sends_data_to_cloud(self):
        denied_policy = FakePolicy(allowed=False)
        denied_gateway = AuthorizationGateway(
            denied_policy, audit=lambda *_: self.audit_events.append("denied")
        )
        provider = HybridProvider(
            self.local, self.cloud, cloud_tasks=["summarize"],
            cloud_authorization_gateway=denied_gateway,
            cloud_principal=self.principal,
            cloud_policy_revision="policy-v1",
        )
        with self.assertRaisesRegex(PermissionError, "trusted_cloud_authorization_denied"):
            provider.generate_classified(
                "summarize", "hello", data_classification="public", cloud_consent=True,
                cloud_consent_id="consent-opaque-1",
            )
        self.assertEqual(self.cloud.calls, [])

    def test_audit_failure_never_sends_data_to_cloud(self):
        gateway = AuthorizationGateway(
            FakePolicy(),
            audit=lambda *_: (_ for _ in ()).throw(RuntimeError("audit offline")),
        )
        provider = HybridProvider(
            self.local, self.cloud, cloud_tasks=["summarize"],
            cloud_authorization_gateway=gateway,
            cloud_principal=self.principal,
            cloud_policy_revision="policy-v1",
        )
        with self.assertRaisesRegex(PermissionError, "trusted_cloud_authorization_denied"):
            provider.generate_classified(
                "summarize", "hello", data_classification="public", cloud_consent=True,
                cloud_consent_id="consent-opaque-1",
            )
        self.assertEqual(self.cloud.calls, [])

    def test_gateway_principal_and_revision_must_be_injected_together(self):
        with self.assertRaisesRegex(TypeError, "gateway, principal and policy revision"):
            HybridProvider(
                self.local, self.cloud,
                cloud_authorization_gateway=self.gateway,
            )

    def test_confidential_data_never_routes_to_cloud(self):
        result = self.provider.generate_classified(
            "summarize", "secret", data_classification="confidential",
            cloud_consent=True,
        )
        self.assertEqual(result, "local:secret")
        self.assertEqual(self.cloud.calls, [])

    def test_unclassified_data_defaults_to_local(self):
        result = self.provider.generate_classified(
            "summarize", "unknown", data_classification="unspecified",
            cloud_consent=True,
        )
        self.assertEqual(result, "local:unknown")
        self.assertEqual(self.cloud.calls, [])

    def test_non_allowlisted_task_stays_local(self):
        result = self.provider.generate_classified(
            "research", "hello", data_classification="public",
            cloud_consent=True,
        )
        self.assertEqual(result, "local:hello")

    def test_private_task_fails_closed_when_local_unavailable(self):
        self.local.available = False
        with self.assertRaisesRegex(RuntimeError, "No provider is authorized"):
            self.provider.generate_classified(
                "summarize", "private", data_classification="confidential",
                cloud_consent=True,
            )
        self.assertEqual(self.cloud.calls, [])

    def test_cloud_unavailable_uses_local_for_public_task(self):
        self.cloud.available = False
        result = self.provider.generate_classified(
            "summarize", "hello", data_classification="public",
            cloud_consent=True,
        )
        self.assertEqual(result, "local:hello")
        self.assertEqual(self.policy.requests, [])

    def test_text_capability_is_required_by_default(self):
        with self.assertRaisesRegex(RuntimeError, "No provider is authorized"):
            self.provider.generate_classified(
                "summarize", "hello", data_classification="confidential",
                local_capabilities=[],
            )
        self.assertEqual(self.local.calls, [])
        self.assertEqual(self.cloud.calls, [])

    def test_capability_mismatch_fails_closed(self):
        with self.assertRaisesRegex(RuntimeError, "No provider is authorized"):
            self.provider.generate_classified(
                "summarize", "image", data_classification="confidential",
                required_capabilities=["vision"],
                local_capabilities=["text"],
            )


    def test_per_call_principal_cannot_replace_host_injected_identity(self):
        caller_principal = Principal(
            principal_id="attacker-controlled-owner", kind="human",
            permissions=frozenset({"provider:cloud_generate"}),
        )
        with self.assertRaisesRegex(PermissionError, "authenticated_request_principal_mismatch"):
            self.provider.generate_classified(
                "summarize", "hello", data_classification="public",
                cloud_consent=True, cloud_consent_id="consent-opaque-1",
                principal=caller_principal,
            )
        self.assertEqual(self.cloud.calls, [])
        self.assertEqual(self.local.calls, [])
        self.assertEqual(self.policy.requests, [])

    def test_call_time_principal_cannot_replace_missing_host_authorization(self):
        provider = HybridProvider(self.local, self.cloud, cloud_tasks=["summarize"])
        with self.assertRaisesRegex(PermissionError, "trusted_cloud_authorization_unavailable"):
            provider.generate_classified(
                "summarize", "hello", data_classification="public",
                cloud_consent=True, cloud_consent_id="consent-opaque-1",
                principal=self.principal,
            )
        self.assertEqual(self.cloud.calls, [])
        self.assertEqual(self.local.calls, [])


if __name__ == "__main__":
    unittest.main()
