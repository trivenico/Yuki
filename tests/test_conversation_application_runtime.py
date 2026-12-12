import tempfile
import unittest
from pathlib import Path

from core.agent_execution_loop import AgentExecutionLoop
from core.conversation_application_runtime import build_conversation_application_runtime
from core.conversation_store import ConversationStore
from core.guarded_tool_runtime import GuardedToolRuntime
from core.approval_audit import SQLiteApprovalAuditLog
from core.approval_recovery import ApprovalRecoveryScanner
from core.tool_execution_ledger import SQLiteToolExecutionLedger
from core.structured_tool_protocol import StructuredToolProtocol


class _NoTools:
    def authorize_tool(self, name):
        return False


def _agent_loop():
    def model(**kwargs):
        return {"text": "ok", "tool_calls": {"tool_calls": []}}
    return AgentExecutionLoop(model, StructuredToolProtocol(GuardedToolRuntime({}, _NoTools())))


class ConversationApplicationRuntimeTests(unittest.TestCase):
    def test_composes_service_and_shutdown_is_safe_to_repeat(self):
        with tempfile.TemporaryDirectory() as directory:
            store = ConversationStore(Path(directory) / "conversations.sqlite3")
            runtime = build_conversation_application_runtime(
                {}, agent_loop=_agent_loop(), owner_id="local-owner-123",
                store_factory=lambda config: store,
            )
            self.assertIs(runtime.store, store)
            self.assertEqual(runtime.owner_id, "local-owner-123")
            self.assertIsNotNone(runtime.conversations)
            runtime.close()
            runtime.close()
            # ConversationStore uses per-operation connections; closing the
            # application runtime must not invalidate subsequent store objects.
            reopened = ConversationStore(Path(directory) / "conversations.sqlite3")
            self.assertEqual(reopened.list_conversations(owner_id="local-owner-123"), [])

    def test_active_conversation_shutdown_defers_all_dependent_resources(self):
        class CloseOnce:
            def __init__(self):
                self.calls = 0
            def close(self):
                self.calls += 1

        class TrackedStore(ConversationStore):
            def __init__(self, path):
                super().__init__(path)
                self.close_calls = 0
            def close(self):
                self.close_calls += 1
                super().close()

        with tempfile.TemporaryDirectory() as directory:
            memory = CloseOnce()
            owner = CloseOnce()
            store = TrackedStore(Path(directory) / "active-close.sqlite3")
            runtime = build_conversation_application_runtime(
                {}, agent_loop=_agent_loop(), store_factory=lambda config: store,
                memory_for_owner=memory, owner_loop_lifecycle=owner,
            )
            original_close = runtime.conversations.close

            def refuse_close():
                raise RuntimeError("conversation_service_has_active_replies")

            runtime.conversations.close = refuse_close
            with self.assertRaisesRegex(RuntimeError, "shutdown was incomplete"):
                runtime.close()
            self.assertEqual(memory.calls, 0)
            self.assertEqual(owner.calls, 0)
            self.assertEqual(store.close_calls, 0)

            runtime.conversations.close = original_close
            runtime.close()
            self.assertEqual(memory.calls, 1)
            self.assertEqual(owner.calls, 1)
            self.assertEqual(store.close_calls, 1)

    def test_runtime_refreshes_approval_recovery_candidates(self):
        with tempfile.TemporaryDirectory() as directory:
            audit = SQLiteApprovalAuditLog(str(Path(directory) / "approval-audit.sqlite3"))
            audit.append(event_type="execution_started", pending_id="pending-1",
                         actor="owner", skill_id="email.send")
            scanner = ApprovalRecoveryScanner(audit)
            store = ConversationStore(Path(directory) / "conversations.sqlite3")
            runtime = build_conversation_application_runtime(
                {}, agent_loop=_agent_loop(), store_factory=lambda config: store,
                approval_recovery_scanner=scanner,
            )
            candidates = runtime.refresh_approval_recovery()
            self.assertEqual(len(candidates), 1)
            self.assertEqual(candidates[0].status, "interrupted")
            self.assertEqual(runtime.recovery_candidates, candidates)
            runtime.close()
            with self.assertRaisesRegex(RuntimeError, "runtime is closed"):
                runtime.refresh_approval_recovery()

    def test_runtime_rejects_invalid_recovery_scanner_before_opening_store(self):
        opened = []
        with self.assertRaisesRegex(TypeError, "ApprovalRecoveryScanner"):
            build_conversation_application_runtime(
                {}, agent_loop=_agent_loop(), approval_recovery_scanner=object(),
                store_factory=lambda config: opened.append(True),
            )
        self.assertEqual(opened, [])

    def test_owner_loop_lifecycle_is_closed_once_with_application(self):
        class OwnerResources:
            def __init__(self):
                self.close_calls = 0
            def close(self):
                self.close_calls += 1

        with tempfile.TemporaryDirectory() as directory:
            resources = OwnerResources()
            store = ConversationStore(Path(directory) / "owner-runtime.sqlite3")
            runtime = build_conversation_application_runtime(
                {}, agent_loop=_agent_loop(), store_factory=lambda config: store,
                agent_loop_for_owner=lambda owner: _agent_loop(),
                owner_loop_lifecycle=resources,
            )
            self.assertIs(runtime.owner_loop_lifecycle, resources)
            runtime.close()
            runtime.close()
            self.assertEqual(resources.close_calls, 1)

    def test_partial_shutdown_retries_only_resources_that_failed(self):
        class CloseOnce:
            def __init__(self, fail_first=False):
                self.calls = 0
                self.fail_first = fail_first
            def close(self):
                self.calls += 1
                if self.fail_first and self.calls == 1:
                    raise OSError("temporary close failure")

        with tempfile.TemporaryDirectory() as directory:
            memory = CloseOnce(fail_first=True)
            owner = CloseOnce()
            store = ConversationStore(Path(directory) / "partial-close.sqlite3")
            runtime = build_conversation_application_runtime(
                {}, agent_loop=_agent_loop(), store_factory=lambda config: store,
                memory_for_owner=memory, owner_loop_lifecycle=owner,
            )
            with self.assertRaisesRegex(RuntimeError, "shutdown was incomplete"):
                runtime.close()
            self.assertEqual(memory.calls, 1)
            self.assertEqual(owner.calls, 1)
            # Retry must not close successful resources twice.
            runtime.close()
            self.assertEqual(memory.calls, 2)
            self.assertEqual(owner.calls, 1)
            runtime.close()
            self.assertEqual(memory.calls, 2)
            self.assertEqual(owner.calls, 1)

    def test_failed_composition_retains_owner_lifecycle_when_close_fails(self):
        class FailingOwner:
            def close(self):
                raise OSError("temporary close failure")

        owner = FailingOwner()
        with self.assertRaisesRegex(RuntimeError, "store failure") as raised:
            build_conversation_application_runtime(
                {}, agent_loop=_agent_loop(), owner_loop_lifecycle=owner,
                store_factory=lambda config: (_ for _ in ()).throw(RuntimeError("store failure")),
            )
        self.assertEqual(raised.exception.yuki_cleanup_failures, (owner,))

    def test_rejects_owner_loop_lifecycle_without_close_before_opening_store(self):
        opened = []
        with self.assertRaisesRegex(TypeError, "owner_loop_lifecycle"):
            build_conversation_application_runtime(
                {}, agent_loop=_agent_loop(), owner_loop_lifecycle=object(),
                store_factory=lambda config: opened.append(True),
            )
        self.assertEqual(opened, [])

    def test_runtime_owns_and_closes_semantic_verifier_once(self):
        class Verifier:
            def __init__(self):
                self.close_calls = 0
            def __call__(self, answer, evidence):
                return {}
            def close(self):
                self.close_calls += 1

        with tempfile.TemporaryDirectory() as directory:
            verifier = Verifier()
            store = ConversationStore(Path(directory) / "verifier.sqlite3")
            runtime = build_conversation_application_runtime(
                {}, agent_loop=_agent_loop(), store_factory=lambda config: store,
                semantic_verifier=verifier,
            )
            self.assertIs(runtime.semantic_verifier, verifier)
            runtime.close()
            runtime.close()
            self.assertEqual(verifier.close_calls, 1)



    def test_failed_composition_closes_all_owned_resources_once(self):
        from unittest.mock import patch

        class Closeable:
            def __init__(self):
                self.close_calls = 0
            def close(self):
                self.close_calls += 1

        with tempfile.TemporaryDirectory() as directory:
            memory = Closeable()
            owner = Closeable()
            verifier = Closeable()
            store = Closeable()
            with patch(
                "core.conversation_application_runtime.ConversationService",
                side_effect=RuntimeError("synthetic service composition failure"),
            ):
                with self.assertRaisesRegex(RuntimeError, "synthetic service composition failure"):
                    build_conversation_application_runtime(
                        {}, agent_loop=_agent_loop(),
                        store_factory=lambda config: store,
                        memory_for_owner=memory,
                        owner_loop_lifecycle=owner,
                        semantic_verifier=verifier,
                    )

            self.assertEqual(store.close_calls, 1)
            self.assertEqual(verifier.close_calls, 1)
            self.assertEqual(memory.close_calls, 1)
            self.assertEqual(owner.close_calls, 1)

    def test_store_factory_failure_closes_precomposed_dependencies(self):
        class Closeable:
            def __init__(self, name, events):
                self.name = name
                self.events = events
            def close(self):
                self.events.append(self.name)

        events = []
        memory = Closeable("memory", events)
        owner = Closeable("owner", events)
        verifier = Closeable("verifier", events)

        def fail_store(_config):
            raise OSError("synthetic store initialization failure")

        with self.assertRaisesRegex(OSError, "synthetic store initialization failure"):
            build_conversation_application_runtime(
                {}, agent_loop=_agent_loop(), store_factory=fail_store,
                memory_for_owner=memory, owner_loop_lifecycle=owner,
                semantic_verifier=verifier,
            )

        self.assertEqual(events, ["owner", "verifier", "memory"])

    def test_failed_composition_deduplicates_shared_cleanup_resources(self):
        from unittest.mock import patch

        class Closeable:
            def __init__(self):
                self.close_calls = 0
            def close(self):
                self.close_calls += 1

        with tempfile.TemporaryDirectory() as directory:
            shared = Closeable()
            with patch(
                "core.conversation_application_runtime.ConversationService",
                side_effect=RuntimeError("synthetic service composition failure"),
            ):
                with self.assertRaisesRegex(RuntimeError, "synthetic service composition failure"):
                    build_conversation_application_runtime(
                        {}, agent_loop=_agent_loop(),
                        store_factory=lambda config: shared,
                        memory_for_owner=shared,
                        owner_loop_lifecycle=shared,
                        semantic_verifier=shared,
                    )
            self.assertEqual(shared.close_calls, 1)

    def test_startup_refresh_scans_mcp_recovery_authority(self):
        with tempfile.TemporaryDirectory() as directory:
            audit = SQLiteApprovalAuditLog(str(Path(directory) / "mcp-audit.sqlite3"))
            ledger = SQLiteToolExecutionLedger(str(Path(directory) / "mcp-ledger.sqlite3"))
            scanner = ApprovalRecoveryScanner(audit, ledger)
            runtime = build_conversation_application_runtime(
                {}, agent_loop=_agent_loop(),
                store_factory=lambda config: ConversationStore(Path(directory) / "conversation.sqlite3"),
                mcp_recovery_scanner=scanner, tool_execution_ledger=ledger,
            )
            self.assertIs(runtime.mcp_recovery_scanner, scanner)
            self.assertEqual(runtime.refresh_approval_recovery(), ())
            self.assertEqual(runtime.mcp_recovery_candidates, ())
            runtime.close()

    def test_mcp_recovery_scanner_must_share_application_ledger(self):
        with tempfile.TemporaryDirectory() as directory:
            audit = SQLiteApprovalAuditLog(str(Path(directory) / "audit.sqlite3"))
            scanner_ledger = SQLiteToolExecutionLedger(str(Path(directory) / "scanner-ledger.sqlite3"))
            configured_ledger = SQLiteToolExecutionLedger(str(Path(directory) / "configured-ledger.sqlite3"))
            scanner = ApprovalRecoveryScanner(audit, scanner_ledger)
            with self.assertRaisesRegex(ValueError, "must share the configured execution ledger"):
                build_conversation_application_runtime(
                    {}, agent_loop=_agent_loop(), mcp_recovery_scanner=scanner,
                    tool_execution_ledger=configured_ledger,
                    store_factory=lambda config: self.fail("store must not open"),
                )

    def test_api_runtime_can_leave_owner_resolution_to_authenticated_surface(self):
        with tempfile.TemporaryDirectory() as directory:
            store = ConversationStore(Path(directory) / "api.sqlite3")
            runtime = build_conversation_application_runtime(
                {}, agent_loop=_agent_loop(), store_factory=lambda config: store,
            )
            self.assertIsNone(runtime.owner_id)
            runtime.close()

    def test_rejects_invalid_owner_scope_before_opening_store(self):
        opened = []
        with self.assertRaisesRegex(ValueError, "owner_id"):
            build_conversation_application_runtime(
                {}, agent_loop=_agent_loop(), owner_id=" ",
                store_factory=lambda config: opened.append(True),
            )
        self.assertEqual(opened, [])

    def test_rejects_invalid_dependencies_before_opening_store(self):
        opened = []
        with self.assertRaisesRegex(TypeError, "AgentExecutionLoop"):
            build_conversation_application_runtime(
                {}, agent_loop=object(), store_factory=lambda config: opened.append(True),
            )
        self.assertEqual(opened, [])


    def test_strict_verifier_policy_is_enforced_before_opening_shared_store(self):
        from unittest.mock import patch
        opened = []
        with patch.dict("os.environ", {"YUKI_REQUIRE_SEMANTIC_VERIFIER": "true"}):
            with self.assertRaisesRegex(RuntimeError, "no independent semantic verifier"):
                build_conversation_application_runtime(
                    {}, agent_loop=_agent_loop(),
                    store_factory=lambda config: opened.append(True),
                )
        self.assertEqual(opened, [])

    def test_invalid_strict_verifier_policy_is_rejected_before_opening_shared_store(self):
        from unittest.mock import patch
        opened = []
        with patch.dict("os.environ", {"YUKI_REQUIRE_SEMANTIC_VERIFIER": "enabled"}):
            with self.assertRaisesRegex(RuntimeError, "exactly 'true' or 'false'"):
                build_conversation_application_runtime(
                    {}, agent_loop=_agent_loop(),
                    store_factory=lambda config: opened.append(True),
                )
        self.assertEqual(opened, [])


if __name__ == "__main__":
    unittest.main()
