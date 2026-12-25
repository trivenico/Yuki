import hashlib
import tempfile
import unittest
from pathlib import Path

from core.authorization import AuthorizationDecision, Principal
from core.authorization_gateway import AuthorizationGateway
from core.cloud_consent_store import CloudConsentAuthorizationPolicy, SQLiteCloudConsentStore
from providers.hybrid import HybridProvider


class Provider:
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
        return self.name + ":" + prompt


class Policy:
    def __init__(self, allowed=True):
        self.allowed = allowed
        self.requests = []

    def authorize(self, request):
        self.requests.append(request)
        return AuthorizationDecision(self.allowed, "decision-1", "policy-v1",
                                      "allowed" if self.allowed else "denied")


class ClassifiedHybridProviderTests(unittest.TestCase):
    def setUp(self):
        self.local = Provider("local")
        self.cloud = Provider("cloud")
        self.policy = Policy()
        self.audit = []
        self.gateway = AuthorizationGateway(
            self.policy, audit=lambda request, decision: self.audit.append((request, decision)))
        self.principal = Principal(
            "owner-1", "human", permissions=frozenset({"provider:cloud_generate"}))

    def make_provider(self, gateway=None):
        return HybridProvider(
            self.local, self.cloud, cloud_tasks={"summarize"},
            cloud_authorization_gateway=gateway,
            cloud_policy_revision="policy-v1" if gateway else None,
        )

    def test_default_and_compatibility_entry_points_are_local_only(self):
        provider = self.make_provider(self.gateway)
        self.assertEqual(provider.generate("private"), "local:private")
        self.assertEqual(provider.generate_for("summarize", "private"), "local:private")
        self.assertEqual(self.cloud.calls, [])

    def test_public_cloud_dispatch_consumes_single_use_grant(self):
        with tempfile.TemporaryDirectory() as directory:
            store = SQLiteCloudConsentStore(Path(directory) / "consent.sqlite3")
            prompt = "hello"
            destination = hashlib.sha256(
                HybridProvider._cloud_provider_identity(self.cloud).encode("utf-8")
            ).hexdigest()
            token = store.issue(
                owner_id="owner-1", task_id="summarize", classification="public",
                prompt_digest=hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
                destination_digest=destination)
            policy = CloudConsentAuthorizationPolicy(self.policy, store)
            gateway = AuthorizationGateway(
                policy, audit=lambda request, decision: self.audit.append((request, decision)))
            provider = self.make_provider(gateway)
            self.assertEqual(provider.generate_classified(
                "summarize", prompt, data_classification="public",
                cloud_consent=True, cloud_consent_id=token, principal=self.principal), "cloud:hello")
            with self.assertRaises(PermissionError):
                provider.generate_classified(
                    "summarize", prompt, data_classification="public",
                    cloud_consent=True, cloud_consent_id=token, principal=self.principal)
            self.assertEqual(self.cloud.calls, ["hello"])

    def test_cloud_dispatch_requires_request_scoped_principal(self):
        with tempfile.TemporaryDirectory() as directory:
            store = SQLiteCloudConsentStore(Path(directory) / "consent.sqlite3")
            prompt = "hello"
            destination = hashlib.sha256(
                HybridProvider._cloud_provider_identity(self.cloud).encode("utf-8")
            ).hexdigest()
            token = store.issue(
                owner_id="owner-1", task_id="summarize", classification="public",
                prompt_digest=hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
                destination_digest=destination)
            policy = CloudConsentAuthorizationPolicy(self.policy, store)
            gateway = AuthorizationGateway(policy, audit=lambda *_: None)
            provider = self.make_provider(gateway)
            with self.assertRaises(PermissionError):
                provider.generate_classified(
                    "summarize", prompt, data_classification="public",
                    cloud_consent=True, cloud_consent_id=token)
            self.assertEqual(self.cloud.calls, [])

    def test_public_and_boolean_consent_without_gateway_never_dispatches(self):
        provider = self.make_provider()
        with self.assertRaises(PermissionError):
            provider.generate_classified(
                "summarize", "hello", data_classification="public",
                cloud_consent=True, cloud_consent_id="opaque-consent", principal=self.principal)
        self.assertEqual(self.cloud.calls, [])

    def test_confidential_and_unclassified_data_remain_local(self):
        provider = self.make_provider(self.gateway)
        self.assertEqual(provider.generate_classified(
            "summarize", "secret", data_classification="confidential",
            cloud_consent=True), "local:secret")
        self.assertEqual(provider.generate_classified(
            "summarize", "unknown", data_classification="unspecified",
            cloud_consent=True), "local:unknown")
        self.assertEqual(self.cloud.calls, [])

    def test_audit_failure_denies_cloud_dispatch(self):
        gateway = AuthorizationGateway(
            self.policy, audit=lambda *_: (_ for _ in ()).throw(RuntimeError("audit offline")))
        provider = self.make_provider(gateway)
        with self.assertRaises(PermissionError):
            provider.generate_classified(
                "summarize", "hello", data_classification="public",
                cloud_consent=True, cloud_consent_id="opaque-consent", principal=self.principal)
        self.assertEqual(self.cloud.calls, [])


if __name__ == "__main__":
    unittest.main()
