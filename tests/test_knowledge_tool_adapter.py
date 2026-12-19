"""Security contract tests for the request-scoped Knowledge search adapter."""
import json
import tempfile
import unittest
from pathlib import Path

from core.authorization import AuthorizationDecision, Principal
from core.authorization_audit import SQLiteAuthorizationAuditLog
from core.authorization_gateway import AuthorizationGateway
from core.production_security import ProductionSecurityContext
from core.tool_execution_context import ToolExecutionContext
from knowledge.tool_adapter import KnowledgeSearchToolHandler, build_production_knowledge_tool_runtime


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




class _Anchor:
    def __init__(self):
        self.checkpoint = None

    def publish(self, checkpoint):
        self.checkpoint = checkpoint

    def latest(self):
        return self.checkpoint


class _AllowPolicy:
    def authorize(self, request):
        return AuthorizationDecision(True, "decision-1", "policy-1", "allowed")


def _production_security(tmp_path, principal_kind="human", principal_id="owner-1"):
    audit_log = SQLiteAuthorizationAuditLog(str(tmp_path / "authorization-audit.sqlite3"))
    anchor = _Anchor()
    anchor.publish(audit_log.checkpoint())
    gateway = AuthorizationGateway(_AllowPolicy(), audit=audit_log)
    return ProductionSecurityContext(
        authorization_gateway=gateway,
        principal_for_actor=lambda actor: Principal(actor, principal_kind),
        principal_for_worker=lambda worker: Principal(worker, "workload", tenant_id="owner-1", agent_id="worker"),
        policy_revision="policy-1",
        audit_anchor=anchor,
    )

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
        self.assertEqual(self.auth.calls, 2)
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



    def test_same_request_verified_result_carries_bound_citation_metadata(self):
        import hashlib
        identity = {
            "format": "yuki-knowledge-citation-v1",
            "source_id": "source-1",
            "generation_id": "generation-1",
            "content_sha256": "a" * 64,
            "chunk_id": "chunk-1",
            "chunk_sha256": "b" * 64,
            "byte_start": 0,
            "byte_end": 18,
        }
        citation_id = hashlib.sha256(json.dumps(
            identity, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        ).encode("utf-8")).hexdigest()
        self.repository.search_published = lambda **kwargs: [{
            "citation_format": "yuki-knowledge-citation-v1",
            "citation_id": citation_id,
            "source_id": "source-1",
            "relative_path": "notes/deployment.md",
            "generation_id": "generation-1",
            "content_sha256": "a" * 64,
            "chunk_id": "chunk-1",
            "chunk_sha256": "b" * 64,
            "chunk_ordinal": 0,
            "byte_start": 0,
            "byte_end": 18,
            "parser_id": "markdown",
            "parser_version": "1",
            "chunker_id": "paragraph",
            "chunker_version": "1",
            "text": "Verified deployment note",
        }]
        output = self.handler.invoke_with_context('{"query":"deployment"}', self.context)
        payload = json.loads(output)
        self.assertEqual(payload["results"][0]["citation_id"], citation_id)
        self.assertEqual(payload["citation_context"]["citations"][0]["reference"], "[K1]")
        self.assertIn(r"notes/deployment\.md", payload["citation_context"]["footnotes"])

    def test_session_revocation_during_retrieval_prevents_output_release(self):
        class RevokedAfterRead:
            def __init__(self, principal):
                self.calls = 0
                self.principal = principal

            def resolve_session(self, token):
                self.calls += 1
                return self.principal if self.calls == 1 else None

        self.auth = RevokedAfterRead(_Principal())
        self.handler = KnowledgeSearchToolHandler(
            self.auth,
            workspace_resolver=lambda principal: "workspace-1",
            repository_for_workspace=lambda workspace: self.repository,
        )
        output = self.handler.invoke_with_context('{"query":"deployment"}', self.context)
        self.assertEqual(output, "Protected Knowledge access denied.")
        self.assertEqual(self.auth.calls, 2)
        self.assertEqual(len(self.repository.calls), 1)


    def test_authorization_version_change_during_retrieval_prevents_release(self):
        class VersionChangesDuringRead:
            def __init__(self):
                self.calls = 0

            def resolve_session(self, token):
                self.calls += 1
                return type("LivePrincipal", (), {
                    "user_id": "owner-1",
                    "authorization_version": 3 if self.calls == 1 else 4,
                })()

        auth = VersionChangesDuringRead()
        handler = KnowledgeSearchToolHandler(
            auth,
            workspace_resolver=lambda principal: "workspace-1",
            repository_for_workspace=lambda workspace: self.repository,
        )
        output = handler.invoke_with_context('{"query":"deployment"}', self.context)
        self.assertEqual(output, "Protected Knowledge access denied.")
        self.assertEqual(auth.calls, 2)
        self.assertEqual(len(self.repository.calls), 1)


    def test_invalid_citation_digest_fails_closed(self):
        self.repository.search_published = lambda **kwargs: [{
            "citation_format": "yuki-knowledge-citation-v1",
            "citation_id": "0" * 64,
            "source_id": "source-1",
            "relative_path": "notes/deployment.md",
            "generation_id": "generation-1",
            "content_sha256": "a" * 64,
            "chunk_id": "chunk-1",
            "chunk_sha256": "b" * 64,
            "chunk_ordinal": 0,
            "byte_start": 0,
            "byte_end": 18,
            "parser_id": "markdown",
            "parser_version": "1",
            "chunker_id": "paragraph",
            "chunker_version": "1",
            "text": "Do not release tampered evidence",
        }]
        self.assertEqual(
            self.handler.invoke_with_context('{"query":"deployment"}', self.context),
            "Protected Knowledge access denied.",
        )


    def test_citations_exclude_results_omitted_by_excerpt_budget(self):
        import hashlib

        results = []
        for index in range(5):
            source_id = f"source-{index}"
            generation_id = f"generation-{index}"
            chunk_id = f"chunk-{index}"
            content_hash = str(index + 1) * 64
            chunk_hash = chr(ord("a") + index) * 64
            identity = {
                "format": "yuki-knowledge-citation-v1",
                "source_id": source_id,
                "generation_id": generation_id,
                "content_sha256": content_hash,
                "chunk_id": chunk_id,
                "chunk_sha256": chunk_hash,
                "byte_start": 0,
                "byte_end": 18,
            }
            citation_id = hashlib.sha256(json.dumps(
                identity, sort_keys=True, separators=(",", ":"),
                ensure_ascii=False, allow_nan=False,
            ).encode("utf-8")).hexdigest()
            results.append({
                "citation_format": "yuki-knowledge-citation-v1",
                "citation_id": citation_id,
                "source_id": source_id,
                "relative_path": f"notes/note-{index}.md",
                "generation_id": generation_id,
                "content_sha256": content_hash,
                "chunk_id": chunk_id,
                "chunk_sha256": chunk_hash,
                "chunk_ordinal": 0,
                "byte_start": 0,
                "byte_end": 18,
                "parser_id": "markdown",
                "parser_version": "1",
                "chunker_id": "paragraph",
                "chunker_version": "1",
                "text": "evidence " * 100,
            })

        self.repository.search_published = lambda **kwargs: results
        output = self.handler.invoke_with_context(
            '{"query":"deployment","limit":5}', self.context
        )
        self.assertLessEqual(len(output), self.handler._max_output_chars)
        payload = json.loads(output)

        # The 2,200-character excerpt budget releases only four of five
        # results. The fifth result must not leave a dangling citation.
        self.assertEqual(len(payload["results"]), 4)
        self.assertEqual(len(payload["citation_context"]["citations"]), 4)
        self.assertIn(r"notes/note\\-3\\.md", payload["citation_context"]["footnotes"])
        self.assertNotIn("notes/note-4.md", payload["citation_context"]["footnotes"])


    def test_production_adapter_requires_central_human_authorization(self):
        from core.authorization import AuthorizationDecision, Principal
        from core.authorization_gateway import AuthorizationGateway
        from core.production_security import ProductionSecurityContext

        class _Policy:
            def __init__(self):
                self.requests = []

            def authorize(self, request):
                self.requests.append(request)
                return AuthorizationDecision(True, "decision-1", "policy-v1", "allowed")

        policy = _Policy()
        gateway = AuthorizationGateway(policy, audit=lambda request, decision: None)
        # Construct the frozen context without its durable-audit bootstrap: this
        # unit test isolates the adapter's identity/action/revision contract.
        security = object.__new__(ProductionSecurityContext)
        object.__setattr__(security, "authorization_gateway", gateway)
        object.__setattr__(security, "principal_for_actor", lambda actor: Principal(actor, "human"))
        object.__setattr__(security, "principal_for_worker", lambda worker: Principal(
            worker, "workload", tenant_id="owner-1", agent_id="worker-1"
        ))
        object.__setattr__(security, "policy_revision", "policy-v1")

        handler = KnowledgeSearchToolHandler(
            self.auth,
            workspace_resolver=lambda principal: "workspace-1",
            repository_for_workspace=lambda workspace: self.repository,
            production_security=security,
        )
        output = handler.invoke_with_context('{"query":"deployment"}', self.context)
        self.assertEqual(json.loads(output)["results"], [])
        self.assertEqual(len(policy.requests), 1)
        request = policy.requests[0]
        self.assertEqual(request.principal, Principal("owner-1", "human"))
        self.assertEqual(request.action, "knowledge:search")
        self.assertTrue(request.resource.startswith("knowledge-workspace:sha256:"))
        self.assertEqual(request.expected_policy_revision, "policy-v1")

    def test_production_policy_denial_prevents_repository_access(self):
        from core.authorization import AuthorizationDecision, Principal
        from core.authorization_gateway import AuthorizationGateway
        from core.production_security import ProductionSecurityContext

        class _DenyPolicy:
            def authorize(self, request):
                return AuthorizationDecision(False, "decision-deny", "policy-v1", "not_granted")

        security = object.__new__(ProductionSecurityContext)
        object.__setattr__(security, "authorization_gateway", AuthorizationGateway(
            _DenyPolicy(), audit=lambda request, decision: None
        ))
        object.__setattr__(security, "principal_for_actor", lambda actor: Principal(actor, "human"))
        object.__setattr__(security, "principal_for_worker", lambda worker: Principal(
            worker, "workload", tenant_id="owner-1", agent_id="worker-1"
        ))
        object.__setattr__(security, "policy_revision", "policy-v1")
        handler = KnowledgeSearchToolHandler(
            self.auth,
            workspace_resolver=lambda principal: "workspace-1",
            repository_for_workspace=lambda workspace: self.repository,
            production_security=security,
        )
        self.assertEqual(
            handler.invoke_with_context('{"query":"deployment"}', self.context),
            "Protected Knowledge access denied.",
        )
        self.assertEqual(self.repository.calls, [])

    def test_production_adapter_denies_workload_principal_before_repository_access(self):
        from core.authorization import Principal
        from core.authorization_gateway import AuthorizationGateway
        from core.production_security import ProductionSecurityContext

        security = object.__new__(ProductionSecurityContext)
        object.__setattr__(security, "authorization_gateway", AuthorizationGateway(
            type("Policy", (), {"authorize": lambda self, request: None})(),
            audit=lambda request, decision: None,
        ))
        object.__setattr__(security, "principal_for_actor", lambda actor: Principal(
            actor, "workload", tenant_id="owner-1", agent_id="worker-1"
        ))
        object.__setattr__(security, "principal_for_worker", lambda worker: Principal(
            worker, "workload", tenant_id="owner-1", agent_id="worker-1"
        ))
        object.__setattr__(security, "policy_revision", "policy-v1")
        handler = KnowledgeSearchToolHandler(
            self.auth,
            workspace_resolver=lambda principal: "workspace-1",
            repository_for_workspace=lambda workspace: self.repository,
            production_security=security,
        )
        self.assertEqual(
            handler.invoke_with_context('{"query":"deployment"}', self.context),
            "Protected Knowledge access denied.",
        )
        self.assertEqual(self.repository.calls, [])

    def test_policy_revision_change_during_search_discards_results(self):
        from core.authorization import AuthorizationDecision, Principal
        from core.authorization_gateway import AuthorizationGateway
        from core.production_security import ProductionSecurityContext

        class _AllowPolicy:
            def authorize(self, request):
                return AuthorizationDecision(True, "decision-1", "policy-v1", "allowed")

        security = object.__new__(ProductionSecurityContext)
        object.__setattr__(security, "authorization_gateway", AuthorizationGateway(
            _AllowPolicy(), audit=lambda request, decision: None
        ))
        object.__setattr__(security, "principal_for_actor", lambda actor: Principal(actor, "human"))
        object.__setattr__(security, "principal_for_worker", lambda worker: Principal(
            worker, "workload", tenant_id="owner-1", agent_id="worker-1"
        ))
        object.__setattr__(security, "policy_revision", "policy-v1")

        handler = KnowledgeSearchToolHandler(
            self.auth,
            workspace_resolver=lambda principal: "workspace-1",
            repository_for_workspace=lambda workspace: self.repository,
            production_security=security,
        )

        def change_policy_during_search(**kwargs):
            self.repository.calls.append(kwargs)
            object.__setattr__(security, "policy_revision", "policy-v2")
            return [{"text": "must not be returned"}]

        self.repository.search_published = change_policy_during_search
        self.assertEqual(
            handler.invoke_with_context('{"query":"deployment"}', self.context),
            "Protected Knowledge access denied.",
        )
        self.assertEqual(len(self.repository.calls), 1)


class ProductionKnowledgeToolRuntimeTests(unittest.TestCase):
    def test_factory_builds_owner_bound_context_required_runtime(self):
        with tempfile.TemporaryDirectory() as directory:
            security = _production_security(Path(directory))
            auth = _Auth(_Principal())
            repository = _Repository()
            runtime = build_production_knowledge_tool_runtime(
                actor_id="owner-1", auth_service=auth, production_security=security,
                workspace_resolver=lambda principal: "workspace-1",
                repository_for_workspace=lambda workspace: repository,
            )
            self.assertEqual(runtime.principal, Principal("owner-1", "human"))
            self.assertEqual(runtime.policy_revision, "policy-1")
            missing_context = runtime.invoke("knowledge_search", '{"query":"notes"}')
            self.assertIn("trusted execution context is required", missing_context)
            context = ToolExecutionContext(
                actor_id="owner-1", session_token="opaque-session-token", request_id="request-1",
            )
            output = runtime.invoke("knowledge_search", '{"query":"notes"}', execution_context=context)
            payload = json.loads(output)
            self.assertEqual(payload["trust"], "untrusted_retrieval_evidence")
            self.assertEqual(len(repository.calls), 1)

    def test_factory_rejects_workload_principal(self):
        with tempfile.TemporaryDirectory() as directory:
            security = _production_security(Path(directory), principal_kind="workload")
            with self.assertRaises(PermissionError):
                build_production_knowledge_tool_runtime(
                    actor_id="owner-1", auth_service=_Auth(_Principal()),
                    production_security=security, workspace_resolver=lambda principal: "workspace-1",
                    repository_for_workspace=lambda workspace: _Repository(),
                )

    def test_factory_requires_production_security_context(self):
        with self.assertRaises(TypeError):
            build_production_knowledge_tool_runtime(
                actor_id="owner-1", auth_service=_Auth(_Principal()),
                production_security=object(), workspace_resolver=lambda principal: "workspace-1",
                repository_for_workspace=lambda workspace: _Repository(),
            )


if __name__ == "__main__":
    unittest.main()
