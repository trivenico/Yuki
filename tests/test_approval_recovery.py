"""Tests for restart-time approval execution recovery discovery."""
import sqlite3
import tempfile
import unittest
from pathlib import Path

from core.approval_audit import SQLiteApprovalAuditLog
from core.approval_recovery import ApprovalRecoveryCandidate, ApprovalRecoveryScanner
from core.tool_execution_ledger import SQLiteToolExecutionLedger
from automation.workflow_approval import AuthenticatedPrincipal


class ApprovalRecoveryScannerTests(unittest.TestCase):
    def _ledger_binding(self, candidate):
        execution_id = __import__("hashlib").sha256(
            ("yuki-approved-execution:v1:" + candidate.pending_id_hash).encode()
        ).hexdigest()
        payload_hash = __import__("hashlib").sha256(b'{"operation":"verified"}').hexdigest()
        return {"execution_id": execution_id, "calls": (("call_1", candidate.skill_id, payload_hash),)}

    def _ledger(self, tmp, pending_id, skill_id, state):
        ledger = SQLiteToolExecutionLedger(str(Path(tmp) / "ledger.sqlite3"))
        pending_hash = __import__("hashlib").sha256(pending_id.encode()).hexdigest()
        execution_id = __import__("hashlib").sha256(
            ("yuki-approved-execution:v1:" + pending_hash).encode()
        ).hexdigest()
        ledger.prepare(execution_id, "call_1", skill_id, {"operation": "verified"})
        if state in {"claimed", "started", "completed"}:
            ledger.claim(execution_id, "call_1")
        if state in {"started", "completed"}:
            ledger.mark_started(execution_id, "call_1")
        if state == "completed":
            ledger.complete(execution_id, "call_1", "Provider receipt verified")
        return ledger
    def test_scanner_binding_waits_for_in_progress_scan(self):
        import threading
        with tempfile.TemporaryDirectory() as tmp:
            audit = SQLiteApprovalAuditLog(str(Path(tmp) / "audit.sqlite3"))
            ledger = SQLiteToolExecutionLedger(str(Path(tmp) / "ledger.sqlite3"))
            scanner = ApprovalRecoveryScanner(audit)
            entered = threading.Event()
            release = threading.Event()
            attached = threading.Event()
            original_verify = audit.verify_chain

            def blocking_verify():
                entered.set()
                release.wait(1.0)
                return original_verify()

            audit.verify_chain = blocking_verify
            scan_thread = threading.Thread(target=scanner.scan)
            scan_thread.start()
            self.assertTrue(entered.wait(1.0))

            def attach():
                scanner.attach_execution_ledger(ledger)
                attached.set()

            attach_thread = threading.Thread(target=attach)
            attach_thread.start()
            self.assertFalse(attached.wait(0.05))
            release.set()
            scan_thread.join(timeout=1.0)
            attach_thread.join(timeout=1.0)
            self.assertTrue(attached.is_set())
            self.assertIs(scanner.execution_ledger, ledger)
            self.assertFalse(scan_thread.is_alive())
            self.assertFalse(attach_thread.is_alive())

    def test_mcp_audit_identity_can_bind_its_single_ledger_call_without_external_resolver(self):
        import tempfile
        from pathlib import Path
        from core.approval_audit import MCPExecutionAudit
        with tempfile.TemporaryDirectory() as tmp:
            audit_log = SQLiteApprovalAuditLog(str(Path(tmp) / "audit.sqlite3"))
            ledger = SQLiteToolExecutionLedger(str(Path(tmp) / "ledger.sqlite3"))
            execution_id = "a" * 64
            call_id = "mcp_" + "b" * 32
            arguments = {"query": "safe"}
            digest = ledger._payload_hash(arguments)
            callback = MCPExecutionAudit(audit_log, owner_id="local-cli",
                provider_id="docs", account_id="local")
            callback.record_execution("execution_started", "c" * 32, "search_docs",
                digest, execution_id=execution_id, call_id=call_id)
            ledger.prepare(execution_id, call_id, "search_docs", arguments)
            ledger.claim(execution_id, call_id)
            ledger.mark_started(execution_id, call_id)
            scanner = ApprovalRecoveryScanner(audit_log, ledger)
            candidates = scanner.scan()
            self.assertEqual(len(candidates), 1)
            self.assertEqual(candidates[0].ledger_status, "started")
            self.assertRegex(candidates[0].skill_id, r"^mcp:[a-f0-9]{64}:[a-f0-9]{32}$")

    def test_recovery_binding_must_match_structured_audit_identity(self):
        candidate = ApprovalRecoveryCandidate(
            pending_id_hash="a" * 64, actor_hash="b" * 64, skill_id="mcp:provider",
            started_event_id=1, started_at="2026-01-01T00:00:00+00:00",
            status="outcome_unknown", execution_id="c" * 64, call_id="call-1",
            payload_hash="d" * 64,
        )
        scanner = ApprovalRecoveryScanner(
            SQLiteApprovalAuditLog(":memory:"),
            ledger_binding_resolver=lambda _candidate: {
                "execution_id": "e" * 64,
                "calls": (("call-1", "publish", "d" * 64),),
            },
        )
        with self.assertRaisesRegex(PermissionError, "do not match"):
            scanner._ledger_binding(candidate)

    def test_scan_classifies_interrupted_and_ambiguous_without_replaying(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "audit.sqlite3")
            audit = SQLiteApprovalAuditLog(path)
            audit.append(event_type="execution_started", pending_id="pending-interrupted",
                         actor="owner", skill_id="email.send")
            audit.append(event_type="execution_started", pending_id="pending-unknown",
                         actor="owner", skill_id="calendar.create")
            audit.append(event_type="outcome_unknown", pending_id="pending-unknown",
                         actor="owner", skill_id="calendar.create")
            audit.append(event_type="execution_started", pending_id="pending-complete",
                         actor="owner", skill_id="notes.write")
            audit.append(event_type="executed", pending_id="pending-complete",
                         actor="owner", skill_id="notes.write")

            candidates = ApprovalRecoveryScanner(audit, principal_resolver=lambda _: AuthenticatedPrincipal("admin-1", "session-admin", frozenset({"approval:recovery:resolve"}), "admin")).scan()
            self.assertEqual([item.status for item in candidates],
                             ["interrupted", "outcome_unknown"])
            self.assertEqual(len(candidates), 2)
            self.assertTrue(all(item.pending_id_hash for item in candidates))
            self.assertTrue(all(not hasattr(item, "pending_id") for item in candidates))
            self.assertTrue(all(not hasattr(item, "arguments") for item in candidates))

    def test_scan_correlates_audit_candidates_with_durable_ledger_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            audit = SQLiteApprovalAuditLog(str(root / "audit.sqlite3"))
            ledger = SQLiteToolExecutionLedger(str(root / "ledger.sqlite3"))
            pending_id = "pending-correlated"
            pending_hash = __import__("hashlib").sha256(pending_id.encode()).hexdigest()
            execution_id = __import__("hashlib").sha256(
                ("yuki-approved-execution:v1:" + pending_hash).encode()
            ).hexdigest()
            audit.append(event_type="execution_started", pending_id=pending_id,
                         actor="owner", skill_id="mail.send")
            ledger.prepare(execution_id, "call_1", "mail.send", {"operation": "verified"})
            scanner = ApprovalRecoveryScanner(audit, ledger, ledger_binding_resolver=self._ledger_binding)
            candidate = scanner.scan()[0]
            self.assertEqual(candidate.ledger_status, "prepared")
            ledger.claim(execution_id, "call_1")
            candidate = scanner.scan()[0]
            self.assertEqual(candidate.ledger_status, "claimed")
            self.assertEqual(candidate.ledger_records[0]["state"], "claimed")
            self.assertNotIn("private@example.test", repr(candidate))
            ledger.mark_started(execution_id, "call_1")
            self.assertEqual(scanner.scan()[0].ledger_status, "started")
            ledger.mark_unknown(execution_id, "call_1")
            self.assertEqual(scanner.scan()[0].ledger_status, "unknown")

    def test_scan_reports_missing_ledger_after_recovery_anchor(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            audit = SQLiteApprovalAuditLog(str(root / "audit.sqlite3"))
            ledger = SQLiteToolExecutionLedger(str(root / "ledger.sqlite3"))
            audit.append(event_type="execution_started", pending_id="pending-before-prepare",
                         actor="owner", skill_id="mail.send")
            candidate = ApprovalRecoveryScanner(audit, ledger, ledger_binding_resolver=self._ledger_binding).scan()[0]
            self.assertEqual(candidate.ledger_status, "missing")
            self.assertEqual(candidate.ledger_records, ())

    def test_scan_reports_completed_ledger_when_audit_completion_is_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            audit = SQLiteApprovalAuditLog(str(root / "audit.sqlite3"))
            ledger = SQLiteToolExecutionLedger(str(root / "ledger.sqlite3"))
            pending_id = "pending-completed"
            pending_hash = __import__("hashlib").sha256(pending_id.encode()).hexdigest()
            execution_id = __import__("hashlib").sha256(
                ("yuki-approved-execution:v1:" + pending_hash).encode()
            ).hexdigest()
            ledger.prepare(execution_id, "call_1", "mail.send", {"to": "private@example.test"})
            ledger.claim(execution_id, "call_1")
            ledger.mark_started(execution_id, "call_1")
            ledger.complete(execution_id, "call_1", "Provider result durably recorded")
            audit.append(event_type="execution_started", pending_id=pending_id,
                         actor="owner", skill_id="mail.send")
            candidate = ApprovalRecoveryScanner(audit, ledger, ledger_binding_resolver=self._ledger_binding).scan()[0]
            self.assertEqual(candidate.ledger_status, "completed")
            self.assertEqual(candidate.ledger_records[0]["state"], "completed")

    def test_scan_fails_closed_when_audit_chain_is_tampered(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "audit.sqlite3")
            audit = SQLiteApprovalAuditLog(path)
            audit.append(event_type="execution_started", pending_id="pending-1",
                         actor="owner", skill_id="notes.write")
            with sqlite3.connect(path) as db:
                db.execute("UPDATE approval_audit_events SET skill_id = 'tampered'")
            with self.assertRaisesRegex(RuntimeError, "integrity_check_failed"):
                ApprovalRecoveryScanner(audit, principal_resolver=lambda _: AuthenticatedPrincipal("admin-1", "session-admin", frozenset({"approval:recovery:resolve"}), "admin")).scan()

    def test_resolution_is_append_only_reasoned_and_removes_candidate_without_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            audit = SQLiteApprovalAuditLog(str(Path(tmp) / "audit.sqlite3"))
            audit.append(event_type="execution_started", pending_id="pending-1",
                         actor="owner-1", skill_id="email.send")
            ledger = self._ledger(tmp, "pending-1", "email.send", "completed")
            scanner = ApprovalRecoveryScanner(audit, ledger, ledger_binding_resolver=self._ledger_binding, principal_resolver=lambda _: AuthenticatedPrincipal("admin-1", "session-admin", frozenset({"approval:recovery:resolve"}), "admin"))
            candidate = scanner.scan()[0]
            event_id = scanner.resolve(
                candidate, request_context="trusted-admin", decision="executed",
                reason="Verified provider receipt and matching message identifier",
            )
            self.assertGreater(event_id, candidate.started_event_id)
            self.assertEqual(scanner.scan(), ())
            self.assertTrue(audit.verify_chain())
            events = audit.list_events(limit=10)
            resolution = next(item for item in events if item["event_id"] == event_id)
            self.assertEqual(resolution["event_type"], "recovery_resolved_executed")
            self.assertEqual(resolution["actor_hash"], audit._digest("admin-1"))
            self.assertNotIn("admin-1", str(events))
            self.assertNotIn("Verified provider receipt", str(events))

    def test_resolution_rejects_duplicate_stale_and_weak_decisions(self):
        with tempfile.TemporaryDirectory() as tmp:
            audit = SQLiteApprovalAuditLog(str(Path(tmp) / "audit.sqlite3"))
            audit.append(event_type="execution_started", pending_id="pending-1",
                         actor="owner-1", skill_id="email.send")
            ledger = self._ledger(tmp, "pending-1", "email.send", "claimed")
            scanner = ApprovalRecoveryScanner(audit, ledger, ledger_binding_resolver=self._ledger_binding, principal_resolver=lambda _: AuthenticatedPrincipal("admin-1", "session-admin", frozenset({"approval:recovery:resolve"}), "admin"))
            candidate = scanner.scan()[0]
            with self.assertRaisesRegex(ValueError, "recovery_reason_required"):
                scanner.resolve(candidate, request_context="trusted-admin", decision="executed", reason="no")
            with self.assertRaisesRegex(ValueError, "invalid_recovery_decision"):
                scanner.resolve(candidate, request_context="trusted-admin", decision="retry", reason="Enough evidence to resolve this incident")
            scanner.resolve(candidate, request_context="trusted-admin", decision="not_executed",
                            reason="Provider confirms no side effect occurred")
            with self.assertRaises(PermissionError):
                scanner.resolve(candidate, request_context="trusted-admin", decision="executed",
                                reason="A conflicting later review was attempted")

    def test_resolution_rejects_candidate_after_execution_becomes_terminal(self):
        with tempfile.TemporaryDirectory() as tmp:
            audit = SQLiteApprovalAuditLog(str(Path(tmp) / "audit.sqlite3"))
            audit.append(event_type="execution_started", pending_id="pending-terminal",
                         actor="owner-1", skill_id="email.send")
            ledger = self._ledger(tmp, "pending-terminal", "email.send", "completed")
            scanner = ApprovalRecoveryScanner(audit, ledger, ledger_binding_resolver=self._ledger_binding, principal_resolver=lambda _: AuthenticatedPrincipal("admin-1", "session-admin", frozenset({"approval:recovery:resolve"}), "admin"))
            stale_candidate = scanner.scan()[0]
            audit.append(event_type="executed", pending_id="pending-terminal",
                         actor="owner-1", skill_id="email.send")
            with self.assertRaisesRegex(ValueError, "recovery_candidate_stale"):
                scanner.resolve(
                    stale_candidate, request_context="trusted-admin", decision="executed",
                    reason="Verified provider receipt and matching message identifier",
                )

    def test_resolution_rejects_candidate_after_new_execution_attempt(self):
        with tempfile.TemporaryDirectory() as tmp:
            audit = SQLiteApprovalAuditLog(str(Path(tmp) / "audit.sqlite3"))
            audit.append(event_type="execution_started", pending_id="pending-retry",
                         actor="owner-1", skill_id="email.send")
            ledger = self._ledger(tmp, "pending-retry", "email.send", "claimed")
            scanner = ApprovalRecoveryScanner(audit, ledger, ledger_binding_resolver=self._ledger_binding, principal_resolver=lambda _: AuthenticatedPrincipal("admin-1", "session-admin", frozenset({"approval:recovery:resolve"}), "admin"))
            stale_candidate = scanner.scan()[0]
            audit.append(event_type="execution_started", pending_id="pending-retry",
                         actor="owner-1", skill_id="email.send")
            with self.assertRaisesRegex(ValueError, "recovery_candidate_stale"):
                scanner.resolve(
                    stale_candidate, request_context="trusted-admin", decision="not_executed",
                    reason="Provider confirms no side effect occurred",
                )

    def test_unresolved_review_remains_visible_and_can_be_finally_resolved(self):
        with tempfile.TemporaryDirectory() as tmp:
            audit = SQLiteApprovalAuditLog(str(Path(tmp) / "audit.sqlite3"))
            audit.append(event_type="execution_started", pending_id="pending-1",
                         actor="owner-1", skill_id="email.send")
            ledger = self._ledger(tmp, "pending-1", "email.send", "completed")
            scanner = ApprovalRecoveryScanner(audit, ledger, ledger_binding_resolver=self._ledger_binding, principal_resolver=lambda _: AuthenticatedPrincipal("admin-1", "session-admin", frozenset({"approval:recovery:resolve"}), "admin"))
            candidate = scanner.scan()[0]
            scanner.resolve(candidate, request_context="trusted-admin", decision="unresolved",
                            reason="Current provider evidence is inconclusive")
            visible = scanner.scan()
            self.assertEqual(len(visible), 1)
            self.assertEqual(visible[0].status, "unresolved")
            scanner.resolve(visible[0], request_context="trusted-admin", decision="executed",
                            reason="Later verified receipt confirms execution")
            self.assertEqual(scanner.scan(), ())

    def test_ledger_is_not_assumed_to_share_approval_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            audit = SQLiteApprovalAuditLog(str(Path(tmp) / "audit.sqlite3"))
            audit.append(event_type="execution_started", pending_id="pending-unbound",
                         actor="owner-1", skill_id="email.send")
            ledger = self._ledger(tmp, "pending-unbound", "email.send", "completed")
            scanner = ApprovalRecoveryScanner(
                audit, ledger,
                principal_resolver=lambda _: AuthenticatedPrincipal(
                    "admin-1", "session-admin",
                    frozenset({"approval:recovery:resolve"}), "admin",
                ),
            )
            candidate = scanner.scan()[0]
            self.assertEqual(candidate.ledger_status, "identity_unbound")
            with self.assertRaisesRegex(PermissionError, "identity is not configured"):
                scanner.resolve(
                    candidate, request_context="trusted", decision="executed",
                    reason="Provider receipt confirms the operation completed",
                )

    def test_ledger_binding_rejects_unexpected_tool_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            audit = SQLiteApprovalAuditLog(str(Path(tmp) / "audit.sqlite3"))
            audit.append(event_type="execution_started", pending_id="pending-wrong-tool",
                         actor="owner-1", skill_id="email.send")
            ledger = self._ledger(tmp, "pending-wrong-tool", "calendar.delete", "completed")
            scanner = ApprovalRecoveryScanner(
                audit, ledger,
                ledger_binding_resolver=self._ledger_binding,
                principal_resolver=lambda _: AuthenticatedPrincipal(
                    "admin-1", "session-admin",
                    frozenset({"approval:recovery:resolve"}), "admin",
                ),
            )
            with self.assertRaisesRegex(RuntimeError, "tool_identity_mismatch"):
                scanner.resolve(
                    scanner.scan()[0], request_context="trusted", decision="executed",
                    reason="Provider receipt confirms the operation completed",
                )

    def test_ledger_binding_rejects_payload_digest_mismatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            audit = SQLiteApprovalAuditLog(str(Path(tmp) / "audit.sqlite3"))
            audit.append(event_type="execution_started", pending_id="pending-wrong-payload",
                         actor="owner-1", skill_id="email.send")
            ledger = SQLiteToolExecutionLedger(str(Path(tmp) / "ledger.sqlite3"))
            pending_hash = __import__("hashlib").sha256(b"pending-wrong-payload").hexdigest()
            execution_id = __import__("hashlib").sha256(
                ("yuki-approved-execution:v1:" + pending_hash).encode()
            ).hexdigest()
            ledger.prepare(execution_id, "call_1", "email.send", {"operation": "different"})
            scanner = ApprovalRecoveryScanner(
                audit, ledger, ledger_binding_resolver=self._ledger_binding,
                principal_resolver=lambda _: AuthenticatedPrincipal(
                    "admin-1", "session-admin",
                    frozenset({"approval:recovery:resolve"}), "admin",
                ),
            )
            with self.assertRaisesRegex(RuntimeError, "tool_identity_mismatch"):
                scanner.resolve(
                    scanner.scan()[0], request_context="trusted", decision="executed",
                    reason="Provider evidence was reviewed",
                )

    def test_final_resolution_requires_ledger_evidence_and_fences_non_execution(self):
        with tempfile.TemporaryDirectory() as tmp:
            audit = SQLiteApprovalAuditLog(str(Path(tmp) / "audit.sqlite3"))
            audit.append(event_type="execution_started", pending_id="pending-no-ledger",
                         actor="owner-1", skill_id="mail.send")
            candidate = ApprovalRecoveryScanner(audit).scan()[0]
            admin = lambda _: AuthenticatedPrincipal(
                "admin-1", "session-admin",
                frozenset({"approval:recovery:resolve"}), "admin",
            )
            with self.assertRaisesRegex(PermissionError, "Durable execution evidence"):
                ApprovalRecoveryScanner(audit, principal_resolver=admin).resolve(
                    candidate, request_context="trusted", decision="executed",
                    reason="Provider receipt confirms the message was delivered",
                )
            self.assertEqual(ApprovalRecoveryScanner(audit).scan()[0], candidate)

        with tempfile.TemporaryDirectory() as tmp:
            audit = SQLiteApprovalAuditLog(str(Path(tmp) / "audit.sqlite3"))
            audit.append(event_type="execution_started", pending_id="pending-fenced",
                         actor="owner-1", skill_id="mail.send")
            ledger = self._ledger(tmp, "pending-fenced", "mail.send", "claimed")
            scanner = ApprovalRecoveryScanner(audit, ledger, ledger_binding_resolver=self._ledger_binding, principal_resolver=admin)
            candidate = scanner.scan()[0]
            event_id = scanner.resolve(
                candidate, request_context="trusted", decision="not_executed",
                reason="Provider confirms no operation was dispatched",
            )
            execution_id = __import__("hashlib").sha256(
                ("yuki-approved-execution:v1:" + candidate.pending_id_hash).encode()
            ).hexdigest()
            fence = ledger.get_recovery_fence(execution_id, "call_1")
            self.assertEqual(fence["decision"], "not_executed")
            self.assertFalse(fence["audit_pending"])
            self.assertEqual(fence["audit_event_id"], event_id)
            self.assertIsNone(ledger.mark_started(execution_id, "call_1"))

    def test_executed_resolution_rejects_incomplete_ledger_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            audit = SQLiteApprovalAuditLog(str(Path(tmp) / "audit.sqlite3"))
            audit.append(event_type="execution_started", pending_id="pending-incomplete",
                         actor="owner-1", skill_id="mail.send")
            ledger = self._ledger(tmp, "pending-incomplete", "mail.send", "started")
            scanner = ApprovalRecoveryScanner(
                audit, ledger,
                principal_resolver=lambda _: AuthenticatedPrincipal(
                    "admin-1", "session-admin",
                    frozenset({"approval:recovery:resolve"}), "admin",
                ),
            )
            with self.assertRaisesRegex(PermissionError, "completed ledger records"):
                scanner.resolve(
                    scanner.scan()[0], request_context="trusted",
                    decision="executed",
                    reason="Provider receipt confirms the message was delivered",
                )

    def test_resolution_requires_trusted_admin_principal(self):
        with tempfile.TemporaryDirectory() as tmp:
            audit = SQLiteApprovalAuditLog(str(Path(tmp) / "audit.sqlite3"))
            audit.append(event_type="execution_started", pending_id="pending-auth",
                         actor="owner-1", skill_id="email.send")
            candidate = ApprovalRecoveryScanner(audit).scan()[0]
            with self.assertRaisesRegex(PermissionError, "not configured"):
                ApprovalRecoveryScanner(audit).resolve(
                    candidate, request_context="untrusted", decision="executed",
                    reason="Verified provider receipt and matching message identifier",
                )
            for principal in (
                AuthenticatedPrincipal("user-1", "session-user", frozenset({"approval:recovery:resolve"}), "user"),
                AuthenticatedPrincipal("operator-1", "session-operator", frozenset({"workflow:approve"}), "operator"),
                AuthenticatedPrincipal("admin-2", "session-admin", frozenset({"workflow:approve"}), "admin"),
            ):
                scanner = ApprovalRecoveryScanner(audit, principal_resolver=lambda _, p=principal: p)
                with self.assertRaises(PermissionError):
                    scanner.resolve(
                        candidate, request_context="trusted", decision="executed",
                        reason="Verified provider receipt and matching message identifier",
                    )
            self.assertEqual(ApprovalRecoveryScanner(audit).scan()[0], candidate)

    def test_resolution_rejects_untrusted_resolver_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            audit = SQLiteApprovalAuditLog(str(Path(tmp) / "audit.sqlite3"))
            audit.append(event_type="execution_started", pending_id="pending-forged",
                         actor="owner-1", skill_id="email.send")
            candidate = ApprovalRecoveryScanner(audit).scan()[0]
            scanner = ApprovalRecoveryScanner(audit, principal_resolver=lambda _: {
                "actor_id": "forged", "permissions": ["approval:recovery:resolve"], "role": "admin"
            })
            with self.assertRaises(PermissionError):
                scanner.resolve(
                    candidate, request_context="forged", decision="executed",
                    reason="Verified provider receipt and matching message identifier",
                )

    def test_resolution_reason_hash_is_integrity_protected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "audit.sqlite3")
            audit = SQLiteApprovalAuditLog(path)
            audit.append(event_type="execution_started", pending_id="pending-1",
                         actor="owner-1", skill_id="email.send")
            scanner = ApprovalRecoveryScanner(audit, principal_resolver=lambda _: AuthenticatedPrincipal("admin-1", "session-admin", frozenset({"approval:recovery:resolve"}), "admin"))
            scanner.resolve(scanner.scan()[0], request_context="trusted-admin",
                            decision="unresolved",
                            reason="Insufficient external evidence to determine outcome")
            import sqlite3
            with sqlite3.connect(path) as db:
                db.execute("UPDATE approval_audit_events SET resolution_reason_hash = ? WHERE event_type = 'recovery_unresolved'",
                           ("0" * 64,))
            self.assertFalse(audit.verify_chain())
            with self.assertRaisesRegex(RuntimeError, "integrity_check_failed"):
                scanner.scan()

    def test_scan_limit_is_validated(self):
        with tempfile.TemporaryDirectory() as tmp:
            audit = SQLiteApprovalAuditLog(str(Path(tmp) / "audit.sqlite3"))
            scanner = ApprovalRecoveryScanner(audit, principal_resolver=lambda _: AuthenticatedPrincipal("admin-1", "session-admin", frozenset({"approval:recovery:resolve"}), "admin"))
            for limit in (0, -1, 10001, True):
                with self.assertRaises(ValueError):
                    scanner.scan(limit=limit)


if __name__ == "__main__":
    unittest.main()


    def test_resolution_rejects_non_string_decision_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            audit = SQLiteApprovalAuditLog(str(Path(tmp) / "audit.sqlite3"))
            audit.append(event_type="execution_started", pending_id="pending-invalid-decision",
                         actor="owner-1", skill_id="email.send")
            admin = lambda _: AuthenticatedPrincipal(
                "admin-1", "session-admin",
                frozenset({"approval:recovery:resolve"}), "admin",
            )
            scanner = ApprovalRecoveryScanner(audit, principal_resolver=admin)
            candidate = scanner.scan()[0]
            for decision in (None, [], {}, 1):
                with self.subTest(decision=decision):
                    with self.assertRaisesRegex(ValueError, "invalid_recovery_decision"):
                        scanner.resolve(
                            candidate, request_context="trusted",
                            decision=decision,
                            reason="The decision type must be validated safely.",
                        )
            self.assertEqual(scanner.scan(), (candidate,))
