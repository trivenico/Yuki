import unittest

from core.brain_dependencies import build_brain_dependency_audit


class BrainDependencyAuditTests(unittest.TestCase):
    def test_answer_evidence_validator_is_a_required_conversation_dependency(self):
        from types import SimpleNamespace
        from core.answer_evidence import validate_answer_evidence

        service = SimpleNamespace(answer_evidence_validator=validate_answer_evidence)
        runtime = SimpleNamespace(conversations=service)
        report = build_brain_dependency_audit(object(), runtime, None)
        statuses = {item["key"]: item["status"] for item in report["checks"]}
        self.assertEqual(statuses["answer_evidence_validation"], "connected")
        self.assertEqual(statuses["semantic_claim_verification"], "disabled")

        service.answer_evidence_validator = lambda answer, evidence: {"valid": True}
        report = build_brain_dependency_audit(object(), runtime, None)
        statuses = {item["key"]: item["status"] for item in report["checks"]}
        self.assertEqual(statuses["answer_evidence_validation"], "disconnected")

    def test_semantic_audit_ledger_must_share_conversation_database(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from types import SimpleNamespace
        from core.semantic_verification_audit import SemanticVerificationAuditStore
        from providers.semantic_verifier import IndependentSemanticVerifier

        class Provider:
            def __init__(self, model):
                self.model = model
                self.base_url = "https://provider.invalid"

            def generate_chat(self, **kwargs):
                return {"text": "{}"}

        answer_provider = Provider("answer-model")
        verifier = IndependentSemanticVerifier(
            Provider("verifier-model"), answer_provider=answer_provider,
        )
        with TemporaryDirectory() as directory:
            conversation_path = Path(directory) / "conversation.sqlite3"
            matching_audit = SemanticVerificationAuditStore(conversation_path)
            service = SimpleNamespace(
                store=SimpleNamespace(database_path=conversation_path),
                semantic_verifier=verifier,
                semantic_verification_audit=matching_audit,
            )
            runtime = SimpleNamespace(conversations=service)
            report = build_brain_dependency_audit(answer_provider, runtime, None)
            statuses = {item["key"]: item["status"] for item in report["checks"]}
            self.assertEqual(statuses["semantic_claim_verification"], "connected")
            self.assertEqual(statuses["semantic_verification_audit"], "connected")

            # Distinct Python objects are insufficient when both adapters
            # identify the same model and endpoint.
            verifier.provider = Provider("answer-model")
            verifier.identity = IndependentSemanticVerifier.provider_identity(verifier.provider)
            report = build_brain_dependency_audit(answer_provider, runtime, None)
            statuses = {item["key"]: item["status"] for item in report["checks"]}
            self.assertEqual(statuses["semantic_claim_verification"], "disconnected")

            service.semantic_verification_audit = SemanticVerificationAuditStore(
                Path(directory) / "orphan-audit.sqlite3",
            )
            report = build_brain_dependency_audit(answer_provider, runtime, None)
            statuses = {item["key"]: item["status"] for item in report["checks"]}
            self.assertEqual(statuses["semantic_verification_audit"], "disconnected")

    def test_workspace_knowledge_chat_requires_exact_indexer_and_owner_provider(self):
        from types import SimpleNamespace

        memory = object()
        indexer = SimpleNamespace(memory=memory)
        service = SimpleNamespace(knowledge_indexer=indexer, knowledge_context_for_owner=None)
        runtime = SimpleNamespace(conversations=service)
        report = build_brain_dependency_audit(
            object(), runtime, None, knowledge_indexer=indexer, searchable_memory=memory,
        )
        statuses = {item["key"]: item["status"] for item in report["checks"]}
        self.assertEqual(statuses["workspace_knowledge_chat"], "disconnected")

        service.knowledge_context_for_owner = lambda owner, query, *, max_chars: None
        report = build_brain_dependency_audit(
            object(), runtime, None, knowledge_indexer=indexer, searchable_memory=memory,
        )
        statuses = {item["key"]: item["status"] for item in report["checks"]}
        self.assertEqual(statuses["workspace_knowledge_chat"], "connected")

        service.knowledge_indexer = object()
        report = build_brain_dependency_audit(
            object(), runtime, None, knowledge_indexer=indexer, searchable_memory=memory,
        )
        statuses = {item["key"]: item["status"] for item in report["checks"]}
        self.assertEqual(statuses["workspace_knowledge_chat"], "disconnected")

    def test_missing_composed_dependencies_are_reported(self):
        report = build_brain_dependency_audit(object(), None, None)
        statuses = {item['key']: item['status'] for item in report['checks']}
        self.assertEqual(report['status'], 'degraded')
        self.assertEqual(statuses['executive_planner'], 'disconnected')
        self.assertEqual(statuses['knowledge_memory'], 'disconnected')
        self.assertEqual(statuses['recovery_approval_gate'], 'disconnected')
        self.assertEqual(report['tool_execution'], 'deny_all')
        self.assertEqual(report['side_effects'], 'none')

    def test_planner_knowledge_and_recovery_identity_edges(self):
        planner = object()
        executive = type('Executive', (), {'planner': planner})()
        memory = object()
        indexer = type('Indexer', (), {'memory': memory})()
        gate = type('Gate', (), {'_approve': lambda self, proposal: True,
            'propose': lambda self, *args: None,
            'execute_approved': lambda self, *args: None})()
        audit = type('Audit', (), {'record': lambda self, *args: None,
            'recent': lambda self, *args: []})()
        report = build_brain_dependency_audit(
            object(), None, None, executive_planner=executive, planner=planner,
            knowledge_indexer=indexer, searchable_memory=memory,
            recovery_engine=gate, recovery_audit=audit)
        statuses = {item['key']: item['status'] for item in report['checks']}
        self.assertEqual(statuses['executive_planner'], 'connected')
        self.assertEqual(statuses['knowledge_memory'], 'connected')
        self.assertEqual(statuses['recovery_approval_gate'], 'connected')
        self.assertEqual(statuses['recovery_audit_sink'], 'connected')


    def test_task_plan_registry_and_working_memory_identity(self):
        from types import SimpleNamespace

        store = object()
        loop = object()
        protocol = object()
        dispatcher = SimpleNamespace(_protocol=protocol, _tasks=store)
        orchestrator = SimpleNamespace(
            _store=store, registered_step_ids=frozenset({"research"})
        )
        working_memory = object()
        handler = SimpleNamespace(
            _task_orchestrator=orchestrator, _loop=loop, _store=store,
            _dispatcher=dispatcher, _working_memory=working_memory,
        )
        runtime = SimpleNamespace(
            agent_loop=SimpleNamespace(model=SimpleNamespace(provider=None), tool_protocol=protocol),
            tool_protocol=protocol, agent_handler=handler, dispatcher=dispatcher,
            task_store=store, task_plan_capabilities={"research": ("read_evidence",)},
            task_orchestrator=orchestrator, working_memory=working_memory,
            worker=SimpleNamespace(_store=store),
            recovery=SimpleNamespace(_tasks=store, _audit=None, _ledger=None),
            audit_log=None, execution_ledger=None,
        )
        report = build_brain_dependency_audit(None, None, runtime)
        statuses = {item["key"]: item["status"] for item in report["checks"]}
        self.assertEqual(statuses["task_orchestrator"], "connected")
        self.assertEqual(statuses["task_plan_registry"], "connected")
        self.assertEqual(statuses["task_working_memory"], "connected")

        runtime.task_plan_capabilities = {"untrusted": ("arbitrary",)}
        report = build_brain_dependency_audit(None, None, runtime)
        statuses = {item["key"]: item["status"] for item in report["checks"]}
        self.assertEqual(statuses["task_plan_registry"], "disconnected")


    def test_specialist_runtime_identity_registry_and_owner_session_boundary(self):
        from types import SimpleNamespace

        store = SimpleNamespace(
            owner_digest=lambda owner: "0" * 64,
            list_for_owner=lambda **kwargs: [],
            get_for_owner=lambda *args, **kwargs: None,
            get_by_idempotency_key_for_owner=lambda *args, **kwargs: None,
        )
        runtime = SimpleNamespace(
            store=store, authorize=lambda *args: True,
            get_by_idempotency_key=lambda **kwargs: None,
        )
        agents = {
            "research": SimpleNamespace(enabled=True),
            "coding": SimpleNamespace(enabled=True),
        }
        coordinator = SimpleNamespace(
            runtime=runtime, agents=agents,
            _plan_allowed=lambda *args: True, get_plan=lambda **kwargs: None,
            cancel_plan=lambda **kwargs: None, _set_subtask=lambda *args, **kwargs: True,
        )
        worker = SimpleNamespace(
            runtime=runtime, service_actor_id="worker-service",
            handlers={"research": lambda text: text, "coding": lambda text: text},
        )
        supervisor = SimpleNamespace(runtime=runtime, worker=worker)
        specialist = SimpleNamespace(
            runtime=runtime, coordinator=coordinator, supervisor=supervisor,
            operator_actor_id="local-operator", approval_session_id="session-token",
        )
        report = build_brain_dependency_audit(
            object(), None, None, specialist_runtime=specialist,
        )
        statuses = {item["key"]: item["status"] for item in report["checks"]}
        self.assertEqual(statuses["specialist_runtime_identity"], "connected")
        self.assertEqual(statuses["specialist_handler_registry"], "connected")
        self.assertEqual(statuses["specialist_owner_session_boundary"], "connected")
        self.assertEqual(statuses["specialist_health_routing"], "disabled")

        specialist.health_aware_routing = True
        specialist.health = object()
        specialist.provider_health = object()
        specialist.provider_by_agent = {"research": "selected", "coding": "selected"}
        report = build_brain_dependency_audit(
            object(), None, None, specialist_runtime=specialist,
        )
        statuses = {item["key"]: item["status"] for item in report["checks"]}
        self.assertEqual(statuses["specialist_health_routing"], "disconnected")

        specialist.coordinator._health_router = SimpleNamespace(
            coordinator=coordinator, agent_health=specialist.health,
            provider_health=specialist.provider_health,
            provider_by_agent=specialist.provider_by_agent,
        )
        report = build_brain_dependency_audit(
            object(), None, None, specialist_runtime=specialist,
        )
        statuses = {item["key"]: item["status"] for item in report["checks"]}
        self.assertEqual(statuses["specialist_health_routing"], "connected")

        worker.runtime = object()
        report = build_brain_dependency_audit(
            object(), None, None, specialist_runtime=specialist,
        )
        statuses = {item["key"]: item["status"] for item in report["checks"]}
        self.assertEqual(statuses["specialist_runtime_identity"], "disconnected")
        self.assertEqual(statuses["specialist_handler_registry"], "disconnected")
        self.assertEqual(statuses["specialist_owner_session_boundary"], "disconnected")

    def test_composed_specialist_activation_registry_is_audited(self):
        import tempfile
        from pathlib import Path
        from automation.agent_activation import TrustedHandlerBinding
        from automation.local_worker_runtime import build_local_worker_runtime

        class Provider:
            def probe(self):
                return True
            def is_available(self):
                return True
            def generate(self, prompt):
                return "bounded output"

        with tempfile.TemporaryDirectory() as directory:
            built = build_local_worker_runtime(
                Path(directory), Provider(),
                trusted_specialist_handlers={
                    "translator": TrustedHandlerBinding(
                        lambda _: "trusted translation",
                        frozenset({"translate"}), frozenset(),
                    )
                },
            )
            submitted = built.manifest_store.submit(
                owner_id="manifest-owner",
                manifest={
                    "agent_id": "translator", "name": "Translation Specialist",
                    "version": "1.0.0", "capabilities": ["translate"],
                    "action": "emit", "permissions": [],
                },
            )
            approved = built.manifest_store.review(
                reviewer_id="reviewer", agent_id="translator", version="1.0.0",
                expected_digest=submitted["digest"], approve=True,
            )
            built.activate_specialist(
                actor_id=built.operator_actor_id, agent_id="translator",
                version="1.0.0", expected_digest=approved["digest"],
            )
            report = build_brain_dependency_audit(
                object(), None, None, specialist_runtime=built,
            )
            statuses = {item["key"]: item["status"] for item in report["checks"]}
            self.assertEqual(statuses["specialist_activation_registry"], "connected")
            self.assertEqual(statuses["specialist_handler_registry"], "connected")

    def test_dynamic_host_role_alias_passes_brain_health_routing_audit(self):
        import tempfile
        from pathlib import Path
        from automation.local_worker_runtime import build_local_worker_runtime

        class Provider:
            def probe(self):
                return True
            def is_available(self):
                return True
            def generate(self, prompt):
                return "bounded output"

        with tempfile.TemporaryDirectory() as directory:
            built = build_local_worker_runtime(
                Path(directory), Provider(), health_aware_routing=True,
                trusted_specialist_handler_roles={"translator": "research"},
            )
            self.assertIn("translator", built.provider_by_agent)
            report = build_brain_dependency_audit(
                object(), None, None, specialist_runtime=built,
            )
            statuses = {item["key"]: item["status"] for item in report["checks"]}
            self.assertEqual(statuses["specialist_health_routing"], "connected")
            self.assertEqual(statuses["specialist_handler_registry"], "connected")

    def test_specialist_cancellation_recovery_contract_is_required(self):
        from types import SimpleNamespace

        store = SimpleNamespace(
            owner_digest=lambda owner: "0" * 64,
            list_for_owner=lambda **kwargs: [],
            get_for_owner=lambda *args, **kwargs: None,
            get_by_idempotency_key_for_owner=lambda *args, **kwargs: None,
        )
        runtime = SimpleNamespace(
            store=store, authorize=lambda *args: True,
            get_by_idempotency_key=lambda **kwargs: None,
        )
        coordinator = SimpleNamespace(
            runtime=runtime, agents={"research": SimpleNamespace(enabled=True)},
            _plan_allowed=lambda *args: True, get_plan=lambda **kwargs: None,
            cancel_plan=lambda **kwargs: None, _set_subtask=lambda *args, **kwargs: True,
        )
        worker = SimpleNamespace(
            runtime=runtime, service_actor_id="worker-service",
            handlers={"research": lambda text: text},
        )
        specialist = SimpleNamespace(
            runtime=runtime, coordinator=coordinator,
            supervisor=SimpleNamespace(runtime=runtime, worker=worker),
            operator_actor_id="local-operator", approval_session_id="session-token",
        )
        report = build_brain_dependency_audit(
            object(), None, None, specialist_runtime=specialist,
        )
        statuses = {item["key"]: item["status"] for item in report["checks"]}
        self.assertEqual(statuses["specialist_cancellation_recovery"], "connected")

        delattr(runtime, "get_by_idempotency_key")
        report = build_brain_dependency_audit(
            object(), None, None, specialist_runtime=specialist,
        )
        statuses = {item["key"]: item["status"] for item in report["checks"]}
        self.assertEqual(statuses["specialist_cancellation_recovery"], "disconnected")

    def test_specialist_handler_registry_rejects_unregistered_handler(self):
        from types import SimpleNamespace

        store = SimpleNamespace(
            owner_digest=lambda owner: "0" * 64,
            list_for_owner=lambda **kwargs: [],
            get_for_owner=lambda *args, **kwargs: None,
        )
        runtime = SimpleNamespace(store=store, authorize=lambda *args: True)
        coordinator = SimpleNamespace(
            runtime=runtime, agents={"research": SimpleNamespace(enabled=True)},
            _plan_allowed=lambda *args: True, get_plan=lambda **kwargs: None,
            cancel_plan=lambda **kwargs: None, _set_subtask=lambda *args, **kwargs: True,
        )
        worker = SimpleNamespace(
            runtime=runtime, service_actor_id="worker-service",
            handlers={"research": lambda text: text, "unregistered": lambda text: text},
        )
        specialist = SimpleNamespace(
            runtime=runtime, coordinator=coordinator,
            supervisor=SimpleNamespace(runtime=runtime, worker=worker),
            operator_actor_id="local-operator", approval_session_id="session-token",
        )
        report = build_brain_dependency_audit(
            object(), None, None, specialist_runtime=specialist,
        )
        statuses = {item["key"]: item["status"] for item in report["checks"]}
        self.assertEqual(statuses["specialist_handler_registry"], "disconnected")



if __name__ == '__main__':
    unittest.main()


    def test_required_semantic_verifier_is_reported_disconnected_when_absent(self):
        from types import SimpleNamespace
        from core.answer_evidence import validate_answer_evidence

        service = SimpleNamespace(
            answer_evidence_validator=validate_answer_evidence,
            semantic_verifier=None,
            semantic_verification_audit=None,
        )
        runtime = SimpleNamespace(conversations=service)
        report = build_brain_dependency_audit(
            object(), runtime, None, require_semantic_verifier=True,
        )
        statuses = {item["key"]: item["status"] for item in report["checks"]}
        self.assertEqual(statuses["semantic_claim_verification"], "disconnected")
        self.assertEqual(statuses["semantic_verification_audit"], "disconnected")
        self.assertEqual(report["status"], "degraded")

    def test_optional_semantic_verifier_remains_explicitly_disabled(self):
        from types import SimpleNamespace
        from core.answer_evidence import validate_answer_evidence

        service = SimpleNamespace(
            answer_evidence_validator=validate_answer_evidence,
            semantic_verifier=None,
            semantic_verification_audit=None,
        )
        runtime = SimpleNamespace(conversations=service)
        report = build_brain_dependency_audit(object(), runtime, None)
        statuses = {item["key"]: item["status"] for item in report["checks"]}
        self.assertEqual(statuses["semantic_claim_verification"], "disabled")
        self.assertEqual(statuses["semantic_verification_audit"], "connected")
