import os
import sqlite3
import tempfile
from dataclasses import replace
import unittest
from unittest.mock import Mock

from automation.workflow_approval import AuthenticatedPrincipal
from core.coding_task_runner import SandboxExecutionRequest
from core.sandbox_approval import AuthenticatedSandboxApproval, SandboxApprovalStore


class AuthenticatedSandboxApprovalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.database = os.path.join(self.tmp.name, 'approvals.sqlite3')
        self.store = SandboxApprovalStore(self.database, integrity_key=b"k" * 32)
        self.principal = AuthenticatedPrincipal(
            actor_id="operator-1",
            session_id="session-secret",
            permissions=frozenset({"sandbox:execute"}),
        )
        self.request = SandboxExecutionRequest(
            image="registry.example/yuki@sha256:" + "a" * 64,
            workspace="/srv/yuki/workspace",
            command=("python", "-m", "pytest"),
            timeout_seconds=30,
            memory_mb=512,
            cpu_millis=1000,
            max_output_bytes=4096,
            capabilities=frozenset({"read_workspace"}),
        )

    def tearDown(self):
        self.tmp.cleanup()

    def make_adapter(self, *, resolver=None, authorize=None, confirm=None, context="server-context"):
        return AuthenticatedSandboxApproval(
            request_context=context,
            principal_resolver=resolver or Mock(return_value=self.principal),
            authorize=authorize or Mock(return_value=True),
            confirm=confirm or Mock(return_value=True),
            store=self.store,
        )

    def test_requires_authenticated_permission_authorization_and_confirmation(self):
        resolver, authorize, confirm = Mock(return_value=self.principal), Mock(return_value=True), Mock(return_value=True)
        adapter = self.make_adapter(resolver=resolver, authorize=authorize, confirm=confirm)
        self.assertIs(adapter(self.request), True)
        resolver.assert_called_once_with("server-context")
        with sqlite3.connect(self.database) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM sandbox_approvals').fetchone()[0], 1)
        authorize.assert_called_once_with(self.principal, self.request)
        confirm.assert_called_once_with(self.principal, self.request)

    def test_missing_permission_is_denied_before_authorize_or_confirmation(self):
        principal = AuthenticatedPrincipal("operator-1", "session-secret", frozenset({"workflow:approve"}))
        authorize, confirm = Mock(return_value=True), Mock(return_value=True)
        adapter = self.make_adapter(resolver=Mock(return_value=principal), authorize=authorize, confirm=confirm)
        with self.assertRaises(PermissionError):
            adapter(self.request)
        authorize.assert_not_called()
        confirm.assert_not_called()

    def test_noncanonical_principal_actor_id_is_denied_before_authorization(self):
        principal = AuthenticatedPrincipal(
            actor_id=" operator-1 ",
            session_id="session-secret",
            permissions=frozenset({"sandbox:execute"}),
        )
        authorize, confirm = Mock(return_value=True), Mock(return_value=True)
        adapter = self.make_adapter(
            resolver=Mock(return_value=principal),
            authorize=authorize,
            confirm=confirm,
        )
        with self.assertRaises(PermissionError):
            adapter(self.request)
        authorize.assert_not_called()
        confirm.assert_not_called()

    def test_malformed_actor_and_session_text_are_denied_before_authorization(self):
        malformed_identities = (
            ("operator-1", chr(0xD800)),
            ("operator-" + chr(0xD800), "session-secret"),
            ("operator-1", "s" * 513),
            ("operator-1", " session-secret"),
            ("operator-1", "session-secret "),
            ("o" * 201, "session-secret"),
        )
        for actor_id, session_id in malformed_identities:
            principal = AuthenticatedPrincipal(
                actor_id=actor_id,
                session_id=session_id,
                permissions=frozenset({"sandbox:execute"}),
            )
            authorize, confirm = Mock(return_value=True), Mock(return_value=True)
            adapter = self.make_adapter(
                resolver=Mock(return_value=principal),
                authorize=authorize,
                confirm=confirm,
            )
            with self.subTest(actor_id=repr(actor_id), session_id=repr(session_id)), self.assertRaises(PermissionError):
                adapter(self.request)
            authorize.assert_not_called()
            confirm.assert_not_called()
        with sqlite3.connect(self.database) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM sandbox_approvals").fetchone()[0], 0)

    def test_malformed_permission_entries_are_denied_before_authorization(self):
        malformed_permissions = (
            frozenset({"sandbox:execute", " padded "}),
            frozenset({"sandbox:execute", "x" * 129}),
            frozenset({"sandbox:execute", "bad" + chr(0) + "permission"}),
            frozenset({"sandbox:execute", chr(0xD800)}),
        )
        for permissions in malformed_permissions:
            principal = AuthenticatedPrincipal(
                actor_id="operator-1",
                session_id="session-secret",
                permissions=permissions,
            )
            authorize, confirm = Mock(return_value=True), Mock(return_value=True)
            adapter = self.make_adapter(
                resolver=Mock(return_value=principal),
                authorize=authorize,
                confirm=confirm,
            )
            with self.subTest(permissions=repr(permissions)), self.assertRaises(PermissionError):
                adapter(self.request)
            authorize.assert_not_called()
            confirm.assert_not_called()
        with sqlite3.connect(self.database) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM sandbox_approvals").fetchone()[0], 0)

    def test_untrusted_principal_is_denied(self):
        adapter = self.make_adapter(resolver=Mock(return_value={"actor_id": "forged"}))
        with self.assertRaises(PermissionError):
            adapter(self.request)

    def test_authorization_false_or_exception_fails_closed(self):
        confirm = Mock(return_value=True)
        for authorize in (Mock(return_value=False), Mock(side_effect=RuntimeError("internal"))):
            with self.subTest(authorize=authorize), self.assertRaises(PermissionError):
                self.make_adapter(authorize=authorize, confirm=confirm)(self.request)
        confirm.assert_not_called()

    def test_confirmation_false_or_exception_fails_closed(self):
        for confirm in (Mock(return_value=False), Mock(side_effect=RuntimeError("internal"))):
            with self.subTest(confirm=confirm), self.assertRaises(PermissionError):
                self.make_adapter(confirm=confirm)(self.request)

    def test_capability_change_is_part_of_the_confirmed_request(self):
        captured = []
        adapter = self.make_adapter(confirm=lambda principal, request: captured.append(request) or True)
        write_request = SandboxExecutionRequest(
            image=self.request.image, workspace=self.request.workspace,
            command=self.request.command, timeout_seconds=self.request.timeout_seconds,
            memory_mb=self.request.memory_mb, cpu_millis=self.request.cpu_millis,
            max_output_bytes=self.request.max_output_bytes,
            capabilities=frozenset({"write_workspace"}),
        )
        self.assertIs(adapter(write_request), True)
        self.assertEqual(captured, [write_request])
        self.assertNotEqual(captured[0].capabilities, self.request.capabilities)

    def test_invalid_callbacks_are_rejected_at_construction(self):
        with self.assertRaises(ValueError):
            AuthenticatedSandboxApproval(
                request_context="ctx", principal_resolver=None,
                authorize=lambda p, r: True, confirm=lambda p, r: True,
                store=self.store,
            )


    def test_canonicalizer_rejects_malformed_request_shapes(self):
        malformed = (
            replace(self.request, timeout_seconds=True),
            replace(self.request, timeout_seconds=3601),
            replace(self.request, command=["python", "-m", "pytest"]),
            replace(self.request, capabilities=frozenset()),
            replace(self.request, capabilities=frozenset({"read_workspace", "admin"})),
            replace(self.request, command=("python\x00bad",)),
            replace(self.request, image="image-" + chr(0xD800)),
            replace(self.request, workspace="/srv/" + chr(0xD800)),
            replace(self.request, command=("python", chr(0xD800))),
        )
        for request in malformed:
            with self.subTest(request=request), self.assertRaises(ValueError):
                self.store.canonical_request(request)

    def test_store_rejects_noncanonical_actor_and_session_identifiers(self):
        invalid_pairs = (
            (" operator-1", "session-secret"),
            ("operator-1", " session-secret"),
            ("operator-1", "session-secret "),
            ("operator-1", "s" * 513),
            ("operator-1", chr(0xD800)),
        )
        for actor_id, session_id in invalid_pairs:
            with self.subTest(actor_id=repr(actor_id), session_id=repr(session_id)):
                with self.assertRaises(ValueError):
                    self.store.record_approval(
                        request=self.request, actor_id=actor_id, session_id=session_id,
                    )
        with sqlite3.connect(self.database) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM sandbox_approvals").fetchone()[0], 0)

    def test_store_binds_exact_request_and_hashes_session_secret(self):
        record = self.store.record_approval(
            request=self.request, actor_id=self.principal.actor_id,
            session_id=self.principal.session_id,
        )
        loaded = self.store.get(record.approval_id)
        self.assertEqual(loaded, record)
        import hashlib
        self.assertEqual(record.request_digest, hashlib.sha256(record.request_json.encode()).hexdigest())
        self.assertNotIn(self.principal.session_id, record.request_json)
        self.assertNotEqual(record.session_sha256, self.principal.session_id)

    def test_store_digest_changes_when_workspace_capability_changes(self):
        write_request = SandboxExecutionRequest(
            image=self.request.image, workspace=self.request.workspace,
            command=self.request.command, timeout_seconds=self.request.timeout_seconds,
            memory_mb=self.request.memory_mb, cpu_millis=self.request.cpu_millis,
            max_output_bytes=self.request.max_output_bytes,
            capabilities=frozenset({"write_workspace"}),
        )
        read = self.store.record_approval(
            request=self.request, actor_id="operator-1", session_id="session-secret",
        )
        write = self.store.record_approval(
            request=write_request, actor_id="operator-1", session_id="session-secret",
        )
        self.assertNotEqual(read.request_digest, write.request_digest)

    def test_store_records_are_append_only(self):
        record = self.store.record_approval(
            request=self.request, actor_id="operator-1", session_id="session-secret",
        )
        with sqlite3.connect(self.database) as db:
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("UPDATE sandbox_approvals SET actor_id='forged' WHERE approval_id=?", (record.approval_id,))
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("DELETE FROM sandbox_approvals WHERE approval_id=?", (record.approval_id,))

    def test_store_rejects_corrupt_request_digest_on_read(self):
        record = self.store.record_approval(
            request=self.request, actor_id="operator-1", session_id="session-secret",
        )
        with sqlite3.connect(self.database) as db:
            db.execute("DROP TRIGGER sandbox_approvals_no_update")
            db.execute("UPDATE sandbox_approvals SET request_digest=? WHERE approval_id=?", ("0" * 64, record.approval_id))
        with self.assertRaises(RuntimeError):
            self.store.get(record.approval_id)


    def test_store_rejects_wrong_integrity_key(self):
        record = self.store.record_approval(
            request=self.request, actor_id="operator-1", session_id="session-secret",
        )
        wrong_key_store = SandboxApprovalStore(
            self.database, integrity_key=b"x" * 32,
        )
        with self.assertRaises(RuntimeError):
            wrong_key_store.get(record.approval_id)

    def test_store_requires_host_protected_integrity_key(self):
        with self.assertRaises(ValueError):
            SandboxApprovalStore(self.database, integrity_key=b"short")

    def test_store_detects_actor_metadata_tampering(self):
        record = self.store.record_approval(
            request=self.request, actor_id="operator-1", session_id="session-secret",
        )
        with sqlite3.connect(self.database) as db:
            db.execute("DROP TRIGGER sandbox_approvals_no_update")
            db.execute(
                "UPDATE sandbox_approvals SET actor_id=? WHERE approval_id=?",
                ("forged-operator", record.approval_id),
            )
        with self.assertRaises(RuntimeError):
            self.store.get(record.approval_id)

    def test_store_migrates_legacy_records_and_adds_integrity_digest(self):
        legacy_db = os.path.join(self.tmp.name, "legacy.sqlite3")
        with sqlite3.connect(legacy_db) as db:
            db.execute("""
                CREATE TABLE sandbox_approvals (
                    approval_id TEXT PRIMARY KEY, request_digest TEXT NOT NULL,
                    actor_id TEXT NOT NULL, session_sha256 TEXT NOT NULL,
                    request_json TEXT NOT NULL, created_at TEXT NOT NULL
                )
            """)
            db.execute(
                "INSERT INTO sandbox_approvals VALUES (?, ?, ?, ?, ?, ?)",
                ("a" * 32, "0" * 64, "operator-1", "1" * 64, "{}", "2026-01-01T00:00:00+00:00"),
            )
        # Multiple processes may start against the same legacy database.
        # Schema inspection and ALTER TABLE must remain race-free.
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=8) as pool:
            stores = list(pool.map(lambda _: SandboxApprovalStore(legacy_db, integrity_key=b"k" * 32), range(8)))
        self.assertEqual(len(stores), 8)
        migrated = stores[0]
        with sqlite3.connect(legacy_db) as db:
            columns = {row[1] for row in db.execute("PRAGMA table_info(sandbox_approvals)")}
            self.assertIn("integrity_sha256", columns)
            self.assertIsNone(db.execute(
                "SELECT integrity_hmac FROM sandbox_approvals WHERE approval_id=?", ("a" * 32,)
            ).fetchone()[0])
            triggers = {row[0] for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='trigger'"
            )}
            self.assertIn("sandbox_approvals_no_update", triggers)
            self.assertIn("sandbox_approvals_no_delete", triggers)
        with self.assertRaises(RuntimeError):
            migrated.get("a" * 32)

    def test_concurrent_approval_writes_are_serialized_without_lost_records(self):
        from concurrent.futures import ThreadPoolExecutor

        def record_one(_):
            return self.store.record_approval(
                request=self.request, actor_id="operator-1", session_id="session-secret",
            )

        with ThreadPoolExecutor(max_workers=8) as pool:
            records = list(pool.map(record_one, range(24)))
        self.assertEqual(len({record.approval_id for record in records}), 24)
        with sqlite3.connect(self.database) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM sandbox_approvals").fetchone()[0], 24)


    def test_store_rejects_coordinated_request_and_digest_tampering(self):
        import hashlib

        record = self.store.record_approval(
            request=self.request, actor_id="operator-1", session_id="session-secret",
        )
        tampered_json = record.request_json.replace(
            '"timeout_seconds":30', '"timeout_seconds":31',
        )
        tampered_digest = hashlib.sha256(tampered_json.encode("utf-8")).hexdigest()
        with sqlite3.connect(self.database) as db:
            db.execute("DROP TRIGGER sandbox_approvals_no_update")
            db.execute(
                "UPDATE sandbox_approvals SET request_json=?, request_digest=? WHERE approval_id=?",
                (tampered_json, tampered_digest, record.approval_id),
            )
        # The unkeyed digest is internally consistent; only the host-keyed
        # record authenticator can detect this coordinated database rewrite.
        with self.assertRaises(RuntimeError):
            self.store.get(record.approval_id)


if __name__ == "__main__":
    unittest.main()
