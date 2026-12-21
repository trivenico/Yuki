import hashlib
import tempfile
import threading
import unittest
from unittest.mock import MagicMock
from pathlib import Path

from core.authorization import AuthorizationDecision, AuthorizationRequest, Principal
from core.authorization_gateway import AuthorizationGateway
from core.cloud_consent_store import (
    CloudConsentAuthorizationPolicy,
    CloudConsentGrantService,
    CloudConsentRevocationAuditPending,
    CloudConsentStore,
    SQLiteCloudConsentStore,
)


class SQLiteCloudConsentStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.now = [1000.0]
        self.path = str(Path(self.temp.name) / "consent.sqlite3")
        self.store = SQLiteCloudConsentStore(self.path, clock=lambda: self.now[0])
        self.binding = dict(
            owner_id="owner-1", task_id="summarize", classification="public",
            prompt_digest=hashlib.sha256(b"hello").hexdigest(),
            destination_digest=hashlib.sha256(b"provider:model:endpoint").hexdigest(),
        )

    def tearDown(self):
        self.temp.cleanup()

    def issue(self, **kwargs):
        values = dict(self.binding)
        values.update(kwargs)
        return self.store.issue(**values)

    def test_grant_is_single_use_across_store_instances(self):
        token = self.issue()
        second = SQLiteCloudConsentStore(self.path, clock=lambda: self.now[0])
        self.assertTrue(second.consume(token=token, **self.binding))
        self.assertFalse(self.store.consume(token=token, **self.binding))

    def test_exact_binding_is_required(self):
        token = self.issue()
        wrong = self.binding | {"task_id": "other-task"}
        self.assertFalse(self.store.consume(token=token, **wrong))
        self.assertTrue(self.store.consume(token=token, **self.binding))

    def test_expired_grant_is_rejected(self):
        token = self.issue(ttl_seconds=5)
        self.now[0] += 5
        self.assertFalse(self.store.consume(token=token, **self.binding))

    def test_revoked_grant_is_rejected(self):
        token = self.issue()
        self.assertTrue(self.store.revoke(token=token, owner_id="owner-1"))
        self.assertFalse(self.store.consume(token=token, **self.binding))

    def test_only_public_classification_can_be_granted(self):
        with self.assertRaisesRegex(ValueError, "public_classification"):
            self.issue(classification="confidential")

    def test_ttl_is_bounded(self):
        with self.assertRaisesRegex(ValueError, "ttl_out_of_range"):
            self.issue(ttl_seconds=901)

    def test_concurrent_consumers_have_exactly_one_winner(self):
        token = self.issue()
        barrier = threading.Barrier(2)
        outcomes = []
        def consume():
            barrier.wait()
            outcomes.append(self.store.consume(token=token, **self.binding))
        threads = [threading.Thread(target=consume) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(sorted(outcomes), [False, True])


    def test_authorization_policy_atomically_consumes_exact_grant(self):
        token = self.issue()
        class AllowPolicy:
            def authorize(self, request):
                return AuthorizationDecision(True, "decision-1", "revision-1", "allowed")
        policy = CloudConsentAuthorizationPolicy(AllowPolicy(), self.store)
        request = AuthorizationRequest(
            Principal("owner-1", "human"), "provider:cloud_generate",
            "cloud:class:public:provider-sha256:" + self.binding["destination_digest"]
            + ":prompt-sha256:" + self.binding["prompt_digest"],
            risk="high", task_id="summarize", approval_id=token,
            expected_policy_revision="revision-1")
        self.assertTrue(policy.authorize(request).allowed)
        self.assertFalse(policy.authorize(request).allowed)

    def test_authorization_policy_denies_wrong_owner(self):
        token = self.issue()
        class AllowPolicy:
            def authorize(self, request):
                return AuthorizationDecision(True, "decision-1", "revision-1", "allowed")
        policy = CloudConsentAuthorizationPolicy(AllowPolicy(), self.store)
        request = AuthorizationRequest(
            Principal("different-owner", "human"), "provider:cloud_generate",
            "cloud:class:public:provider-sha256:" + self.binding["destination_digest"]
            + ":prompt-sha256:" + self.binding["prompt_digest"],
            risk="high", task_id="summarize", approval_id=token,
            expected_policy_revision="revision-1")
        self.assertFalse(policy.authorize(request).allowed)


    def test_audit_failure_denies_and_burns_the_one_shot_grant(self):
        token = self.issue()
        class AllowPolicy:
            def authorize(self, request):
                return AuthorizationDecision(True, "decision-1", "revision-1", "allowed")
        policy = CloudConsentAuthorizationPolicy(AllowPolicy(), self.store)
        request = AuthorizationRequest(
            Principal("owner-1", "human"), "provider:cloud_generate",
            "cloud:class:public:provider-sha256:" + self.binding["destination_digest"]
            + ":prompt-sha256:" + self.binding["prompt_digest"],
            risk="high", task_id="summarize", approval_id=token,
            expected_policy_revision="revision-1")
        failed_gateway = AuthorizationGateway(
            policy, audit=lambda *_: (_ for _ in ()).throw(RuntimeError("audit unavailable")))
        with self.assertRaises(PermissionError):
            failed_gateway.require(request)
        healthy_gateway = AuthorizationGateway(policy, audit=lambda *_: None)
        with self.assertRaises(PermissionError):
            healthy_gateway.require(request)

    def test_base_policy_denial_does_not_consume_grant(self):
        token = self.issue()
        class TogglePolicy:
            allowed = False
            def authorize(self, request):
                return AuthorizationDecision(self.allowed, "decision-1", "revision-1",
                    "allowed" if self.allowed else "denied")
        base = TogglePolicy()
        policy = CloudConsentAuthorizationPolicy(base, self.store)
        request = AuthorizationRequest(
            Principal("owner-1", "human"), "provider:cloud_generate",
            "cloud:class:public:provider-sha256:" + self.binding["destination_digest"]
            + ":prompt-sha256:" + self.binding["prompt_digest"],
            risk="high", task_id="summarize", approval_id=token,
            expected_policy_revision="revision-1")
        self.assertFalse(policy.authorize(request).allowed)
        base.allowed = True
        self.assertTrue(policy.authorize(request).allowed)


    def test_cloud_consent_store_contract_accepts_non_sqlite_backend(self):
        class BackendAdapter:
            def issue(self, **kwargs):
                return "opaque-token"
            def consume(self, **kwargs):
                return True
            def revoke(self, **kwargs):
                return True

        backend = BackendAdapter()
        self.assertIsInstance(backend, CloudConsentStore)
        service = CloudConsentGrantService(
            backend,
            verify_owner_approval=lambda **kwargs: True,
            audit=lambda event: None,
        )
        token = service.issue(
            principal=Principal("owner-1", "human"),
            task_id="summarize", classification="public",
            prompt_digest=self.binding["prompt_digest"],
            destination_digest=self.binding["destination_digest"],
            approval_reference="approval-1",
        )
        self.assertEqual(token, "opaque-token")

    def test_grant_service_requires_verified_explicit_owner_approval_and_audits(self):
        events = []
        service = CloudConsentGrantService(
            self.store,
            verify_owner_approval=lambda **kwargs: kwargs["approval_reference"] == "ui-approval-1",
            audit=lambda event: events.append(event),
        )
        token = service.issue(
            principal=Principal("owner-1", "human"),
            task_id="summarize", classification="public",
            prompt_digest=self.binding["prompt_digest"],
            destination_digest=self.binding["destination_digest"],
            approval_reference="ui-approval-1",
        )
        self.assertTrue(token)
        self.assertEqual(
            [event["event"] for event in events],
            ["cloud_consent_grant_issue_requested", "cloud_consent_grant_issued"],
        )
        self.assertNotIn(token, str(events))
        self.assertEqual(events[-1]["grant_hash"], hashlib.sha256(token.encode()).hexdigest())

    def test_grant_service_revokes_unreturned_grant_when_completion_audit_fails(self):
        issued_tokens = []
        original_issue = self.store.issue
        def capture_issue(**kwargs):
            token = original_issue(**kwargs)
            issued_tokens.append(token)
            return token
        self.store.issue = capture_issue
        audit_calls = []
        def audit(event):
            audit_calls.append(event)
            if event["event"] == "cloud_consent_grant_issued":
                raise RuntimeError("audit unavailable")
        service = CloudConsentGrantService(
            self.store, verify_owner_approval=lambda **kwargs: True, audit=audit,
        )
        with self.assertRaisesRegex(PermissionError, "cloud_consent_audit_unavailable"):
            service.issue(
                principal=Principal("owner-1", "human"),
                task_id="summarize", classification="public",
                prompt_digest=self.binding["prompt_digest"],
                destination_digest=self.binding["destination_digest"],
                approval_reference="approval-1",
            )
        self.assertEqual(len(issued_tokens), 1)
        self.assertFalse(self.store.consume(token=issued_tokens[0], **self.binding))
        self.assertEqual(len(audit_calls), 2)

    def test_grant_service_rejects_boolean_claim_without_verified_approval(self):
        service = CloudConsentGrantService(
            self.store, verify_owner_approval=lambda **kwargs: False,
            audit=lambda event: None,
        )
        with self.assertRaisesRegex(PermissionError, "explicit_owner_approval_required"):
            service.issue(
                principal=Principal("owner-1", "human"),
                task_id="summarize", classification="public",
                prompt_digest=self.binding["prompt_digest"],
                destination_digest=self.binding["destination_digest"],
                approval_reference="unverified",
            )

    def test_grant_service_requires_human_principal_and_audit_before_issue(self):
        service = CloudConsentGrantService(
            self.store, verify_owner_approval=lambda **kwargs: True,
            audit=lambda event: (_ for _ in ()).throw(RuntimeError("audit down")),
        )
        with self.assertRaisesRegex(PermissionError, "authenticated_human_owner_required"):
            service.issue(
                principal=Principal("worker-1", "workload"),
                task_id="summarize", classification="public",
                prompt_digest=self.binding["prompt_digest"],
                destination_digest=self.binding["destination_digest"],
                approval_reference="approval-1",
            )
        with self.assertRaisesRegex(PermissionError, "cloud_consent_audit_unavailable"):
            service.issue(
                principal=Principal("owner-1", "human"),
                task_id="summarize", classification="public",
                prompt_digest=self.binding["prompt_digest"],
                destination_digest=self.binding["destination_digest"],
                approval_reference="approval-1",
            )

    def test_grant_service_revoke_is_owner_scoped_and_audited(self):
        events = []
        service = CloudConsentGrantService(
            self.store, verify_owner_approval=lambda **kwargs: True,
            audit=lambda event: events.append(event),
        )
        token = self.issue()
        self.assertFalse(service.revoke(
            principal=Principal("other-owner", "human"), token=token))
        self.assertTrue(service.revoke(
            principal=Principal("owner-1", "human"), token=token))
        self.assertEqual(
            [event["event"] for event in events[-2:]],
            ["cloud_consent_grant_revoke_requested", "cloud_consent_grant_revoked"],
        )

    def test_grant_service_records_revocation_outcome_after_store_transition(self):
        events = []
        service = CloudConsentGrantService(
            self.store, verify_owner_approval=lambda **kwargs: True,
            audit=lambda event: events.append(event),
        )
        token = self.issue()
        self.assertTrue(service.revoke(principal=Principal("owner-1", "human"), token=token))
        self.assertEqual(events[0]["event"], "cloud_consent_grant_revoke_requested")
        self.assertEqual(events[1]["event"], "cloud_consent_grant_revoked")
        self.assertFalse(self.store.consume(token=token, **self.binding))

    def test_revoke_completion_audit_failure_reports_committed_revocation(self):
        token = self.issue()
        events = []

        def audit(event):
            events.append(event["event"])
            if event["event"] == "cloud_consent_grant_revoked":
                raise RuntimeError("audit backend unavailable")

        service = CloudConsentGrantService(
            self.store, verify_owner_approval=lambda **kwargs: True, audit=audit,
        )
        with self.assertRaisesRegex(
            CloudConsentRevocationAuditPending, "cloud_consent_revoked_audit_pending"
        ):
            service.revoke(principal=Principal("owner-1", "human"), token=token)

        self.assertEqual(events, [
            "cloud_consent_grant_revoke_requested", "cloud_consent_grant_revoked",
        ])
        # Revocation committed before the completion audit failed; the grant
        # must remain unusable and callers must not mistake the outcome.
        self.assertFalse(self.store.consume(token=token, **self.binding))

    def test_revoke_completion_audit_false_reports_committed_revocation(self):
        token = self.issue()
        events = []

        def audit(event):
            events.append(event["event"])
            if event["event"] == "cloud_consent_grant_revoked":
                return False

        service = CloudConsentGrantService(
            self.store, verify_owner_approval=lambda **kwargs: True, audit=audit,
        )
        with self.assertRaisesRegex(
            CloudConsentRevocationAuditPending, "cloud_consent_revoked_audit_pending"
        ):
            service.revoke(principal=Principal("owner-1", "human"), token=token)

        self.assertEqual(events, [
            "cloud_consent_grant_revoke_requested", "cloud_consent_grant_revoked",
        ])
        self.assertFalse(self.store.consume(token=token, **self.binding))

    def test_revoke_audit_failure_before_transition_preserves_active_grant(self):
        token = self.issue()
        service = CloudConsentGrantService(
            self.store, verify_owner_approval=lambda **kwargs: True,
            audit=lambda event: (_ for _ in ()).throw(RuntimeError("audit down")),
        )
        self.assertFalse(service.revoke(principal=Principal("owner-1", "human"), token=token))
        self.assertTrue(self.store.consume(token=token, **self.binding))

    def test_raw_owner_and_token_are_not_stored(self):
        token = self.issue()
        with open(self.path, "rb") as handle:
            raw = handle.read()
        self.assertNotIn(b"owner-1", raw)
        self.assertNotIn(token.encode(), raw)



    def test_owner_approval_verifier_receives_exact_authenticated_request_binding(self):
        verified_requests = []
        audit_events = []
        principal = Principal("owner-1", "human")

        def verify_owner_approval(**kwargs):
            verified_requests.append(kwargs)
            return True

        service = CloudConsentGrantService(
            self.store,
            verify_owner_approval=verify_owner_approval,
            audit=lambda event: audit_events.append(event),
        )
        token = service.issue(
            principal=principal,
            task_id=self.binding["task_id"],
            classification=self.binding["classification"],
            prompt_digest=self.binding["prompt_digest"],
            destination_digest=self.binding["destination_digest"],
            approval_reference="approval-ref-exact-binding",
            ttl_seconds=90,
        )

        self.assertTrue(token)
        self.assertEqual(verified_requests, [{
            "principal": principal,
            "approval_reference": "approval-ref-exact-binding",
            "task_id": self.binding["task_id"],
            "classification": self.binding["classification"],
            "prompt_digest": self.binding["prompt_digest"],
            "destination_digest": self.binding["destination_digest"],
        }])
        self.assertEqual(
            [event["event"] for event in audit_events],
            ["cloud_consent_grant_issue_requested", "cloud_consent_grant_issued"],
        )


class PostgresCloudConsentStoreContractTests(unittest.TestCase):
    def test_health_check_executes_minimal_round_trip(self):
        from core.cloud_consent_store import PostgresCloudConsentStore

        store = object.__new__(PostgresCloudConsentStore)
        store._pool = MagicMock()
        connection = store._pool.connection.return_value.__enter__.return_value
        connection.execute.return_value.fetchone.return_value = {"healthy": 1}

        self.assertTrue(store.check_health())
        self.assertEqual(connection.execute.call_count, 2)
        schema_query = connection.execute.call_args_list[0].args[0]
        self.assertIn("FROM yuki_cloud_consent_grants", schema_query)
        self.assertIn("consumed_at", schema_query)
        self.assertEqual(
            connection.execute.call_args_list[1].args[0],
            "SELECT 1 AS healthy",
        )

    def test_health_check_does_not_hide_database_failures(self):
        from core.cloud_consent_store import PostgresCloudConsentStore

        store = object.__new__(PostgresCloudConsentStore)
        store._pool = MagicMock()
        connection = store._pool.connection.return_value.__enter__.return_value
        connection.execute.side_effect = RuntimeError("database unavailable")

        with self.assertRaisesRegex(RuntimeError, "database unavailable"):
            store.check_health()

    def test_health_check_stops_when_consent_schema_is_missing(self):
        from core.cloud_consent_store import PostgresCloudConsentStore

        store = object.__new__(PostgresCloudConsentStore)
        store._pool = MagicMock()
        connection = store._pool.connection.return_value.__enter__.return_value

        def execute(query):
            if "FROM yuki_cloud_consent_grants" in query:
                raise RuntimeError("consent relation or column missing")
            raise AssertionError("round-trip query must not run after schema failure")

        connection.execute.side_effect = execute
        with self.assertRaisesRegex(RuntimeError, "consent relation or column missing"):
            store.check_health()
        connection.execute.assert_called_once()

    def test_context_manager_closes_connection_pool(self):
        from core.cloud_consent_store import PostgresCloudConsentStore

        store = object.__new__(PostgresCloudConsentStore)
        store._pool = MagicMock()

        with store as entered:
            self.assertIs(entered, store)

        store._pool.close.assert_called_once_with()
    def test_database_url_rejects_non_postgresql_schemes_before_connecting(self):
        from core.cloud_consent_store import PostgresCloudConsentStore

        for value in ("sqlite:///tmp/consent.db", "https://example.invalid/db", " postgres://db", "postgresqlx://db"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    PostgresCloudConsentStore._validate_database_url(value)

    def test_database_url_accepts_postgresql_uri_forms(self):
        from core.cloud_consent_store import PostgresCloudConsentStore

        for value in ("postgresql://localhost/yuki?sslmode=verify-full", "postgres://localhost/yuki?sslmode=verify-full"):
            with self.subTest(value=value):
                self.assertEqual(PostgresCloudConsentStore._validate_database_url(value), value)

    def test_database_url_rejects_unix_socket_when_tls_is_required(self):
        from core.cloud_consent_store import PostgresCloudConsentStore

        value = "postgresql:///yuki?sslmode=verify-full"
        with self.assertRaisesRegex(ValueError, "postgresql_tls_requires_tcp_host"):
            PostgresCloudConsentStore._validate_database_url(value)

    def test_database_url_allows_unix_socket_only_when_tls_is_explicitly_disabled(self):
        from core.cloud_consent_store import PostgresCloudConsentStore

        value = "postgresql:///yuki"
        self.assertEqual(
            PostgresCloudConsentStore._validate_database_url(value, require_tls=False),
            value,
        )

    def test_database_url_requires_verified_tls_by_default(self):
        from core.cloud_consent_store import PostgresCloudConsentStore

        for value in ("postgresql://localhost/yuki", "postgresql://localhost/yuki?sslmode=require", "postgresql://localhost/yuki?sslmode=verify-ca"):
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, "sslmode_verify_full"):
                    PostgresCloudConsentStore._validate_database_url(value)

    def test_database_url_rejects_duplicate_tls_modes(self):
        from core.cloud_consent_store import PostgresCloudConsentStore

        value = "postgresql://localhost/yuki?sslmode=verify-full&sslmode=disable"
        with self.assertRaisesRegex(ValueError, "sslmode_verify_full"):
            PostgresCloudConsentStore._validate_database_url(value)

    def test_schema_initialization_flag_requires_boolean(self):
        from core.cloud_consent_store import PostgresCloudConsentStore

        with self.assertRaisesRegex(ValueError, "initialize_schema_must_be_boolean"):
            PostgresCloudConsentStore(
                "postgresql://localhost/yuki?sslmode=verify-full",
                initialize_schema=1,
            )

    def test_database_url_can_disable_tls_requirement_only_explicitly(self):
        from core.cloud_consent_store import PostgresCloudConsentStore

        value = "postgresql://localhost/yuki"
        self.assertEqual(
            PostgresCloudConsentStore._validate_database_url(value, require_tls=False),
            value,
        )

    def test_digest_helper_matches_sqlite_contract(self):
        from core.cloud_consent_store import PostgresCloudConsentStore

        self.assertEqual(
            PostgresCloudConsentStore._digest("owner-1"),
            SQLiteCloudConsentStore._digest("owner-1"),
        )

    def test_binding_reuses_strict_owner_task_and_digest_validation(self):
        from core.cloud_consent_store import PostgresCloudConsentStore

        expected = SQLiteCloudConsentStore._binding(
            "owner-1", "summarize", "public",
            hashlib.sha256(b"hello").hexdigest(),
            hashlib.sha256(b"destination").hexdigest(),
        )
        self.assertEqual(
            PostgresCloudConsentStore._binding(
                "owner-1", "summarize", "public",
                hashlib.sha256(b"hello").hexdigest(),
                hashlib.sha256(b"destination").hexdigest(),
            ),
            expected,
        )
        with self.assertRaises(ValueError):
            PostgresCloudConsentStore._binding(
                " owner-1", "summarize", "public",
                hashlib.sha256(b"hello").hexdigest(),
                hashlib.sha256(b"destination").hexdigest(),
            )

    def test_binding_rejects_non_public_classification(self):
        from core.cloud_consent_store import PostgresCloudConsentStore

        with self.assertRaises(ValueError):
            PostgresCloudConsentStore._binding(
                "owner-1", "summarize", "confidential",
                hashlib.sha256(b"hello").hexdigest(),
                hashlib.sha256(b"destination").hexdigest(),
            )



if __name__ == "__main__":
    unittest.main()
