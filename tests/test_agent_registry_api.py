import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from api.agents import AuthenticatedAgentRegistryAPI
from automation.agent_coordinator import SpecialistAgent, SpecialistAgentCoordinator
from automation.agent_catalog import AgentManifestStore
from automation.agent_activation import AgentActivationRegistry, TrustedHandlerBinding
from automation.agent_health import AgentHealthStore
from automation.provider_health import ProviderHealthStore
from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowRunStore
from core.proactive_alerts import ProactiveAlertStore
from core.notification_preferences import NotificationPreferenceStore
from core.specialist_incident_subscriptions import SpecialistIncidentSubscriptionStore


class FakeAuth:
    def resolve_session(self, token):
        users = {
            "admin": SimpleNamespace(user_id="admin-1", permissions=frozenset({"agents:read", "agents:manage"})),
            "operator": SimpleNamespace(user_id="operator-1", permissions=frozenset({"agents:read"})),
            "user": SimpleNamespace(user_id="user-1", permissions=frozenset()),
        }
        return users.get(token)


class AgentRegistryAPITests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        db = str(Path(self.tmp.name) / "yuki.sqlite3")
        store = WorkflowRunStore(db)
        runtime = TaskRuntime(store, authorize=lambda *_: True)
        self.coordinator = SpecialistAgentCoordinator(
            runtime, db,
            [SpecialistAgent("research", "Research", frozenset({"research"}), "emit")],
            authorize=lambda actor, action, resource: (
                actor in {"admin-1", "operator-1"} and action == "agent:read"
            ) or (actor == "admin-1" and action in {"agent:register", "agent:manage"}),
        )
        self.health = AgentHealthStore(str(Path(self.tmp.name) / "health.sqlite"))
        self.provider_health = ProviderHealthStore(str(Path(self.tmp.name) / "provider-health.sqlite"))
        self.alerts = ProactiveAlertStore(str(Path(self.tmp.name) / "alerts.sqlite"))
        self.preferences = NotificationPreferenceStore(str(Path(self.tmp.name) / "preferences.sqlite"))
        self.incident_subscriptions = SpecialistIncidentSubscriptionStore(
            Path(self.tmp.name) / "incident-subscriptions.sqlite"
        )
        self.catalog = AgentManifestStore(str(Path(self.tmp.name) / "catalog.sqlite"))
        self.activations = AgentActivationRegistry(
            str(Path(self.tmp.name) / "activations.sqlite"), self.catalog,
            {"translator": TrustedHandlerBinding(
                lambda request: request, frozenset({"translate"}), frozenset(),
            )},
        )
        self.preferences.bind_authorized_channel(
            owner_id="operator-1", channel="email", destination_ref="mailbox:verified",
        )
        self.app = AuthenticatedAgentRegistryAPI(
            None, FakeAuth(), self.coordinator, self.health, self.provider_health,
            self.alerts, self.preferences, agent_manifest_store=self.catalog,
            agent_activation_registry=self.activations,
            specialist_incident_subscription_store=self.incident_subscriptions,
        )

    def request(self, method, path, *, token="admin", body=None, extra_headers=()):
        messages = [{"type": "http.request", "body": json.dumps(body).encode() if body is not None else b"", "more_body": False}]
        sent = []
        async def receive():
            return messages.pop(0)
        async def send(message):
            sent.append(message)
        asyncio.run(self.app(
            {"type": "http", "method": method, "path": path,
             "headers": [(b"authorization", f"Bearer {token}".encode()), *extra_headers]},
            receive, send,
        ))
        return sent[0]["status"], json.loads(sent[1].get("body", b"{}") or b"{}"), dict(sent[0]["headers"])

    def test_duplicate_authorization_headers_fail_closed(self):
        status, result, _ = self.request(
            "GET", "/v1/agents", token="admin",
            extra_headers=[(b"authorization", b"Bearer operator")],
        )
        self.assertEqual(status, 401)
        self.assertEqual(result["error"], "authentication_required")

    def test_admin_can_list_and_register_sanitized_agent(self):
        status, result, headers = self.request("GET", "/v1/agents")
        self.assertEqual(status, 200)
        self.assertEqual(result["agents"][0]["agent_id"], "research")
        self.assertNotIn("permissions", result["agents"][0])
        self.assertEqual(headers[b"cache-control"], b"no-store")
        status, result, _ = self.request(
            "POST", "/v1/agents",
            body={"agent_id": "translator", "name": "Translator",
                  "capabilities": ["translate"], "action": "emit", "enabled": True},
        )
        self.assertEqual(status, 201)
        self.assertEqual(result["agent"]["agent_id"], "translator")

    def test_operator_is_read_only_and_user_is_denied(self):
        self.assertEqual(self.request("GET", "/v1/agents", token="operator")[0], 200)
        self.assertEqual(self.request(
            "POST", "/v1/agents", token="operator",
            body={"agent_id": "x", "name": "X", "capabilities": ["x"], "action": "emit", "enabled": True},
        )[0], 403)
        self.assertEqual(self.request("GET", "/v1/agents", token="user")[0], 403)

    def test_admin_can_disable_and_reenable_agent(self):
        status, result, _ = self.request(
            "PATCH", "/v1/agents/research/enabled", body={"enabled": False},
        )
        self.assertEqual(status, 200)
        self.assertFalse(result["agent"]["enabled"])
        self.assertEqual(self.request(
            "PATCH", "/v1/agents/research/enabled", body={"enabled": True},
        )[1]["agent"]["enabled"], True)

    def test_invalid_manifest_and_duplicate_registration_fail_safely(self):
        bad = {"agent_id": "bad", "name": "Bad", "capabilities": ["../x"],
               "action": "shell", "enabled": True}
        self.assertEqual(self.request("POST", "/v1/agents", body=bad)[0], 400)
        valid = {"agent_id": "research", "name": "Duplicate", "capabilities": ["research"],
                 "action": "emit", "enabled": True}
        self.assertEqual(self.request("POST", "/v1/agents", body=valid)[0], 409)

    def test_health_endpoint_reports_unknown_then_live_worker(self):
        status, result, _ = self.request("GET", "/v1/agents/health")
        self.assertEqual(status, 200)
        self.assertEqual(result["agents"][0]["status"], "unknown")
        self.health.heartbeat(worker_id="worker-1", agent_ids=("research",), status="running")
        status, result, _ = self.request("GET", "/v1/agents/health", token="operator")
        self.assertEqual(status, 200)
        self.assertEqual(result["agents"][0]["status"], "healthy")
        self.assertEqual(result["agents"][0]["active_workers"], 1)

    def test_unknown_agent_and_missing_auth(self):
        self.assertEqual(self.request(
            "PATCH", "/v1/agents/missing/enabled", body={"enabled": False},
        )[0], 404)
        self.assertEqual(self.request("GET", "/v1/agents", token="invalid")[0], 401)


    def test_catalog_submission_review_discovery_and_revocation(self):
        manifest = {
            "agent_id": "translator", "name": "Translator", "version": "1.0.0",
            "capabilities": ["translate"], "action": "emit", "permissions": [],
        }
        status, result, _ = self.request(
            "POST", "/v1/agent-manifests", token="user", body={"manifest": manifest},
        )
        self.assertEqual(status, 201)
        pending = result["manifest"]
        self.assertEqual(pending["state"], "pending")
        self.assertEqual(
            self.request("GET", "/v1/agent-manifests", token="operator")[1]["manifests"], [],
        )
        status, result, _ = self.request("GET", "/v1/agent-manifests/pending", token="admin")
        self.assertEqual(status, 200)
        self.assertEqual(result["manifests"][0]["owner_id"], "user-1")
        self.assertEqual(self.request("GET", "/v1/agent-manifests/pending", token="operator")[0], 403)
        self.assertEqual(self.request(
            "POST", "/v1/agent-manifests/translator/1.0.0/review",
            token="operator", body={"digest": pending["digest"], "approve": True},
        )[0], 403)
        status, result, _ = self.request(
            "POST", "/v1/agent-manifests/translator/1.0.0/review",
            token="admin", body={"digest": pending["digest"], "approve": True},
        )
        self.assertEqual(status, 200)
        self.assertEqual(result["manifest"]["state"], "approved")
        self.assertEqual(
            self.request("GET", "/v1/agent-manifests", token="operator")[1]["manifests"][0]["manifest"]["agent_id"],
            "translator",
        )
        user_catalog = self.request("GET", "/v1/agent-manifests", token="user")[1]["manifests"]
        self.assertEqual(user_catalog[0]["manifest"]["agent_id"], "translator")
        self.assertNotIn("owner_id", user_catalog[0])
        status, result, _ = self.request(
            "POST", "/v1/agent-manifests/translator/1.0.0/revoke",
            token="admin", body={"digest": pending["digest"]},
        )
        self.assertEqual(status, 200)
        self.assertEqual(result["manifest"]["state"], "revoked")
        self.assertEqual(self.request("GET", "/v1/agent-manifests", token="operator")[1]["manifests"], [])
        status, audit, _ = self.request(
            "GET", "/v1/agent-manifests/translator/1.0.0/audit", token="admin",
        )
        self.assertEqual(status, 200)
        self.assertEqual([event["action"] for event in audit["events"]],
                         ["submitted", "approved", "revoked"])
        self.assertEqual(audit["events"][0]["actor_id"], "user-1")

    def test_manifest_governance_catalog_is_admin_only_and_includes_terminal_states(self):
        manifest = {
            "agent_id": "reviewed", "name": "Reviewed", "version": "1.0.0",
            "capabilities": ["inspect"], "action": "emit", "permissions": [],
        }
        _, submitted, _ = self.request(
            "POST", "/v1/agent-manifests", token="user", body={"manifest": manifest},
        )
        digest = submitted["manifest"]["digest"]
        self.assertEqual(self.request(
            "POST", "/v1/agent-manifests/reviewed/1.0.0/review",
            token="admin", body={"digest": digest, "approve": True},
        )[0], 200)
        self.assertEqual(self.request(
            "POST", "/v1/agent-manifests/reviewed/1.0.0/revoke",
            token="admin", body={"digest": digest},
        )[0], 200)
        status, result, _ = self.request(
            "GET", "/v1/agent-manifests/governance", token="admin",
        )
        self.assertEqual(status, 200)
        self.assertEqual([item["state"] for item in result["manifests"]], ["revoked"])
        self.assertEqual(result["manifests"][0]["reviewed_by"], "admin-1")
        self.assertEqual(self.request(
            "GET", "/v1/agent-manifests/governance", token="operator",
        )[0], 403)
        self.assertEqual(self.request(
            "POST", "/v1/agent-manifests/governance", token="admin",
        )[0], 405)

    def test_activation_api_is_admin_gated_and_uses_pinned_approved_manifest(self):
        manifest = {
            "agent_id": "translator", "name": "Translator", "version": "1.0.0",
            "capabilities": ["translate"], "action": "emit", "permissions": [],
        }
        _, submitted, _ = self.request(
            "POST", "/v1/agent-manifests", token="user", body={"manifest": manifest},
        )
        digest = submitted["manifest"]["digest"]
        self.assertEqual(self.request(
            "POST", "/v1/agent-manifests/translator/1.0.0/review",
            token="admin", body={"digest": digest, "approve": True},
        )[0], 200)
        self.assertEqual(self.request(
            "POST", "/v1/agent-activations/translator", token="operator",
            body={"version": "1.0.0", "digest": digest},
        )[0], 403)
        status, result, _ = self.request(
            "POST", "/v1/agent-activations/translator", token="admin",
            body={"version": "1.0.0", "digest": digest},
        )
        self.assertEqual(status, 200)
        self.assertEqual(result["activation"]["state"], "active")
        self.assertEqual(self.activations.resolve(agent_id="translator").handler("hello"), "hello")
        self.assertEqual(self.request(
            "GET", "/v1/agent-activations/translator", token="operator",
        )[1]["activation"]["version"], "1.0.0")
        self.assertEqual(
            self.request("GET", "/v1/agent-activations/translator/audit", token="admin")[1]
            ["events"][0]["action"], "activated",
        )

    def test_catalog_review_requires_digest_and_exact_request_shape(self):
        manifest = {
            "agent_id": "summarizer", "name": "Summarizer", "version": "1.0.0",
            "capabilities": ["summarize"], "action": "emit", "permissions": [],
        }
        status, result, _ = self.request(
            "POST", "/v1/agent-manifests", token="user", body={"manifest": manifest},
        )
        self.assertEqual(status, 201)
        digest = result["manifest"]["digest"]
        self.assertEqual(self.request(
            "POST", "/v1/agent-manifests/summarizer/1.0.0/review",
            token="admin", body={"digest": digest, "approve": True, "owner_id": "admin-1"},
        )[0], 400)
        self.assertEqual(self.request(
            "POST", "/v1/agent-manifests/summarizer/1.0.0/review",
            token="admin", body={"digest": "0" * 64, "approve": True},
        )[0], 409)
        self.assertEqual(self.request(
            "GET", "/v1/agent-manifests/summarizer/1.0.0", token="operator",
        )[0], 404)

    def test_provider_health_endpoint_is_read_only_and_permission_gated(self):
        self.provider_health.record_probe(provider_id="provider-a", available=True)
        self.provider_health.record_outcome(
            provider_id="provider-a", agent_id="research",
            succeeded=True, latency_ms=25,
        )
        status, result, headers = self.request("GET", "/v1/providers/health", token="operator")
        self.assertEqual(status, 200)
        self.assertEqual(result["providers"][0]["provider_id"], "provider-a")
        self.assertTrue(result["providers"][0]["available"])
        self.assertEqual(result["providers"][0]["outcome_count"], 1)
        self.assertEqual(headers[b"cache-control"], b"no-store")
        self.assertEqual(self.request("GET", "/v1/providers/health", token="user")[0], 403)
        self.assertEqual(self.request("POST", "/v1/providers/health")[0], 405)

    def test_provider_alerts_are_owner_scoped_and_acknowledgeable(self):
        self.provider_health.record_probe(provider_id="provider-a", available=True)
        for _ in range(5):
            self.provider_health.record_outcome(
                provider_id="provider-a", agent_id="research",
                succeeded=False, latency_ms=50, error_code="provider_error",
            )
        status, result, _ = self.request("GET", "/v1/providers/alerts", token="operator")
        self.assertEqual(status, 200)
        self.assertEqual(len(result["alerts"]), 3)
        alert = next(item for item in result["alerts"] if item["category"] == "provider_circuit_open")
        self.assertIsNone(alert["acknowledged_at"])
        fingerprint = alert["fingerprint"]
        status, result, _ = self.request(
            "POST", "/v1/providers/alerts/" + fingerprint + "/acknowledge",
            token="operator",
        )
        self.assertEqual(status, 200)
        self.assertEqual(result["alert"]["acknowledged_by"], "operator-1")
        self.assertIsNotNone(result["alert"]["acknowledged_at"])
        status, result, _ = self.request("GET", "/v1/providers/alerts", token="operator")
        acknowledged_row = next(item for item in result["alerts"] if item["fingerprint"] == fingerprint)
        self.assertEqual(acknowledged_row["acknowledged_by"], "operator-1")
        self.assertEqual(self.request("GET", "/v1/providers/alerts", token="user")[0], 403)
        self.assertEqual(self.request(
            "POST", "/v1/providers/alerts/" + fingerprint + "/acknowledge",
            token="admin",
        )[0], 404)

    def test_provider_notification_history_is_owner_scoped_and_read_only(self):
        self.provider_health.record_probe(provider_id="provider-a", available=True)
        observed = self.alerts.observe(
            owner_id="operator-1", category="provider_circuit_open",
            subject="provider-a", message="Provider circuit is open.",
            notifications_enabled=True,
        )
        self.assertTrue(observed["notification_due"])
        status, result, headers = self.request(
            "GET", "/v1/providers/notifications", token="operator",
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(result["notifications"]), 1)
        self.assertEqual(result["notifications"][0]["status"], "pending")
        self.assertEqual(headers[b"cache-control"], b"no-store")
        self.assertEqual(
            self.request("GET", "/v1/providers/notifications", token="user")[0], 403,
        )
        self.assertEqual(
            self.request("POST", "/v1/providers/notifications", token="operator")[0], 405,
        )


    def test_incident_subscriptions_require_approved_manifest_ownership(self):
        manifest = {
            "agent_id": "owned-specialist", "name": "Owned Specialist",
            "version": "1.0.0", "capabilities": ["research"],
            "action": "emit", "permissions": [],
        }
        pending = self.catalog.submit(owner_id="user-1", manifest=manifest)
        self.assertEqual(self.request(
            "PUT", "/v1/agent-incident-subscriptions", token="user",
            body={"agent_id": "owned-specialist", "enabled": True},
        )[0], 404)
        self.catalog.review(
            reviewer_id="admin-1", agent_id="owned-specialist", version="1.0.0",
            expected_digest=pending["digest"], approve=True,
        )
        status, result, _ = self.request(
            "PUT", "/v1/agent-incident-subscriptions", token="user",
            body={"agent_id": "owned-specialist", "enabled": True},
        )
        self.assertEqual(status, 200)
        self.assertTrue(result["subscription"]["enabled"])
        self.assertEqual(self.incident_subscriptions.subscribers_for_agent(
            agent_id="owned-specialist",
        ), ("user-1",))
        self.assertEqual(self.request(
            "PUT", "/v1/agent-incident-subscriptions", token="operator",
            body={"agent_id": "owned-specialist", "enabled": True},
        )[0], 404)
        self.assertEqual(self.request(
            "PUT", "/v1/agent-incident-subscriptions", token="admin",
            body={"agent_id": "owned-specialist", "enabled": True},
        )[0], 404)
        self.assertEqual(self.request(
            "PUT", "/v1/agent-incident-subscriptions", token="user",
            body={"agent_id": "owned-specialist", "enabled": True, "owner_id": "admin-1"},
        )[0], 400)
        visible = self.request(
            "GET", "/v1/agent-incident-subscriptions", token="user",
        )[1]["subscriptions"]
        self.assertEqual([item["agent_id"] for item in visible], ["owned-specialist"])
        self.catalog.revoke(
            reviewer_id="admin-1", agent_id="owned-specialist", version="1.0.0",
            expected_digest=pending["digest"],
        )
        self.assertEqual(self.request(
            "PUT", "/v1/agent-incident-subscriptions", token="user",
            body={"agent_id": "owned-specialist", "enabled": False},
        )[0], 200)
        self.assertEqual(self.incident_subscriptions.subscribers_for_agent(
            agent_id="owned-specialist",
        ), ())
        self.assertEqual(self.incident_subscriptions.authorized_subscribers_for_agent(
            agent_id="owned-specialist",
            authorization_check=self.catalog.owner_can_observe_agent,
        ), ())

    def test_notification_preferences_are_owner_scoped_and_require_host_binding(self):
        status, result, _ = self.request("GET", "/v1/notifications/preferences", token="operator")
        self.assertEqual(status, 200)
        self.assertEqual(result["preferences"][0]["channel"], "email")
        self.assertFalse(result["preferences"][0]["enabled"])
        status, result, _ = self.request(
            "PUT", "/v1/notifications/preferences", token="operator",
            body={"channel": "email", "enabled": True},
        )
        self.assertEqual(status, 200)
        self.assertTrue(result["preference"]["enabled"])
        self.assertTrue(self.preferences.is_enabled(owner_id="operator-1", channel="email"))
        self.assertEqual(
            self.request(
                "PUT", "/v1/notifications/preferences", token="operator",
                body={"channel": "push", "enabled": True},
            )[0],
            409,
        )
        status, result, _ = self.request(
            "GET", "/v1/notifications/preferences", token="user",
        )
        self.assertEqual(status, 200)
        self.assertEqual(result["preferences"], [])
        self.assertEqual(
            self.request(
                "PUT", "/v1/notifications/preferences", token="operator",
                body={"channel": "email", "enabled": "true"},
            )[0],
            400,
        )

    def test_provider_alerts_require_configured_store(self):
        app = AuthenticatedAgentRegistryAPI(
            None, FakeAuth(), self.coordinator, self.health, self.provider_health,
        )
        original = self.app
        self.app = app
        try:
            self.assertEqual(self.request("GET", "/v1/providers/alerts")[0], 503)
        finally:
            self.app = original

    def test_provider_health_endpoint_fails_closed_when_not_configured(self):
        app = AuthenticatedAgentRegistryAPI(None, FakeAuth(), self.coordinator, self.health)
        original = self.app
        self.app = app
        try:
            self.assertEqual(self.request("GET", "/v1/providers/health")[0], 503)
        finally:
            self.app = original



if __name__ == "__main__":
    unittest.main()
