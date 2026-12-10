import base64
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock

from companion.memory import MemoryStore
from companion.memory_consent import CompanionMemory, MemoryConsentError
from companion.secure_memory import EncryptedMemoryStore, _AAD


class FakeKeyring:
    def __init__(self):
        self.values = {}
        self.backend = MagicMock(priority=1)

    def get_keyring(self):
        return self.backend

    def get_password(self, service, account):
        return self.values.get((service, account))

    def set_password(self, service, account, value):
        self.values[(service, account)] = value


class EncryptedMemoryTests(unittest.TestCase):
    def setUp(self):
        try:
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        except ImportError:
            self.skipTest("optional cryptography dependency not installed")
        self.aesgcm = AESGCM
        self.keyring = FakeKeyring()
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "memory.enc.json"
        self.store = EncryptedMemoryStore(self.path, keyring_module=self.keyring, aesgcm_class=AESGCM)

    def tearDown(self):
        self.temp.cleanup()

    def test_context_consent_revision_invalidates_previously_captured_prompt_context(self):
        memory = CompanionMemory(store=self.store)
        self.assertFalse(memory.context_enabled)
        memory.enable_context()
        captured = memory.context_revision
        self.assertTrue(memory.context_consent_is_current(captured))
        memory.disable_context()
        self.assertFalse(memory.context_consent_is_current(captured))
        self.assertEqual(memory.context_entries(query="anything"), [])

    def test_consent_revocation_waits_for_inflight_context_retrieval(self):
        import threading

        entry = self.store.add("owner-approved persistent note")
        retrieval_entered = threading.Event()
        release_retrieval = threading.Event()
        revocation_finished = threading.Event()
        results = []

        class BlockingRetriever:
            def search(self, query, *, entries, limit):
                retrieval_entered.set()
                if not release_retrieval.wait(2):
                    raise AssertionError("retrieval test timed out")
                return [{"id": entry["id"]}]

        memory = CompanionMemory(store=self.store, retriever=BlockingRetriever())
        memory.enable_context()

        retrieval_thread = threading.Thread(
            target=lambda: results.extend(memory.context_entries(query="persistent note"))
        )
        retrieval_thread.start()
        self.assertTrue(retrieval_entered.wait(1))

        def revoke():
            memory.disable_context()
            revocation_finished.set()

        revoke_thread = threading.Thread(target=revoke)
        revoke_thread.start()
        self.assertFalse(revocation_finished.wait(0.05))
        release_retrieval.set()
        retrieval_thread.join(1)
        revoke_thread.join(1)

        self.assertFalse(retrieval_thread.is_alive())
        self.assertFalse(revoke_thread.is_alive())
        self.assertEqual([item["id"] for item in results], [entry["id"]])
        self.assertTrue(revocation_finished.is_set())
        self.assertEqual(memory.context_entries(query="persistent note"), [])

    def test_consent_revocation_waits_for_guarded_provider_dispatch(self):
        import threading

        memory = CompanionMemory(store=self.store)
        memory.enable_context()
        revision = memory.context_revision
        dispatch_entered = threading.Event()
        release_dispatch = threading.Event()
        revocation_finished = threading.Event()
        failures = []

        def dispatch():
            try:
                with memory.context_consent_guard(revision):
                    dispatch_entered.set()
                    if not release_dispatch.wait(2):
                        raise AssertionError("dispatch test timed out")
            except Exception as exc:
                failures.append(exc)

        def revoke():
            memory.disable_context()
            revocation_finished.set()

        dispatch_thread = threading.Thread(target=dispatch)
        dispatch_thread.start()
        self.assertTrue(dispatch_entered.wait(1))
        revoke_thread = threading.Thread(target=revoke)
        revoke_thread.start()
        self.assertFalse(revocation_finished.wait(0.05))
        release_dispatch.set()
        dispatch_thread.join(1)
        revoke_thread.join(1)

        self.assertFalse(dispatch_thread.is_alive())
        self.assertFalse(revoke_thread.is_alive())
        self.assertEqual(failures, [])
        self.assertTrue(revocation_finished.is_set())
        self.assertFalse(memory.context_consent_is_current(revision))
        with self.assertRaises(MemoryConsentError):
            with memory.context_consent_guard(revision):
                self.fail("stale consent must not enter the provider guard")

    def test_full_memory_disable_revokes_context_revision_without_deleting_data(self):
        memory = CompanionMemory(store=self.store)
        saved = self.store.add("owner-approved persistent note")
        memory.enable()
        memory.enable_context()
        captured = memory.context_revision
        memory.disable()
        self.assertFalse(memory.context_consent_is_current(captured))
        self.assertEqual(self.store.get(saved["id"])["text"], "owner-approved persistent note")
        self.assertFalse(memory.enabled)
        self.assertFalse(memory.context_enabled)

    def test_memory_store_correction_preserves_identity_and_creation_time(self):
        with tempfile.TemporaryDirectory() as directory:
            store = MemoryStore(Path(directory) / "memory.json")
            created = store.add("Old note", category="note")
            updated = store.update(created["id"], "Corrected note", category="preference")
            self.assertEqual(updated["id"], created["id"])
            self.assertEqual(updated["created_at"], created["created_at"])
            self.assertEqual(updated["text"], "Corrected note")
            self.assertEqual(updated["category"], "preference")
            self.assertIn("updated_at", updated)
            self.assertEqual(updated["provenance"], "owner_confirmed")
            self.assertEqual(updated["confidence"], 1.0)
            self.assertIsNone(store.update("missing", "Not present"))

    def test_owner_correction_preserves_bounded_revision_lineage(self):
        with tempfile.TemporaryDirectory() as directory:
            store = MemoryStore(Path(directory) / "memory.json")
            original = store.add("I prefer tea", category="preference", confidence=0.7)
            first = store.update(original["id"], "I prefer coffee", category="preference")
            second = store.update(original["id"], "I prefer herbal tea", category="preference")
            self.assertEqual(second["id"], original["id"])
            self.assertEqual(second["created_at"], original["created_at"])
            self.assertEqual(second["text"], "I prefer herbal tea")
            self.assertEqual(len(second["correction_history"]), 2)
            self.assertEqual(second["correction_history"][0]["text"], "I prefer tea")
            self.assertEqual(second["correction_history"][0]["provenance"], "owner_explicit")
            self.assertEqual(second["correction_history"][1]["text"], "I prefer coffee")
            self.assertEqual(second["correction_history"][1]["provenance"], "owner_confirmed")
            self.assertEqual(first["correction_history"][0]["text"], "I prefer tea")

    def test_correction_history_is_bounded_and_validated(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "memory.json"
            store = MemoryStore(path)
            item = store.add("Revision 0")
            for index in range(1, 24):
                item = store.update(item["id"], f"Revision {index}")
            self.assertEqual(len(item["correction_history"]), 20)
            self.assertEqual(item["correction_history"][0]["text"], "Revision 3")
            corrupted = dict(item, correction_history=[{"text": "bad"}])
            store._save([corrupted])
            with self.assertRaises(RuntimeError):
                store.list()

    def test_encrypted_retention_policy_persists_and_applies_only_to_new_memories(self):
        existing = self.store.add("saved before policy")
        policy = self.store.get_retention_policy()
        self.assertEqual(policy["category_days"], {"note": None, "preference": None, "lesson": None})
        updated = self.store.set_retention_policy("preference", 30)
        self.assertEqual(updated["category_days"]["preference"], 30)
        reopened = EncryptedMemoryStore(self.path, keyring_module=self.keyring, aesgcm_class=self.aesgcm)
        persisted = reopened.get_retention_policy()
        self.assertEqual(persisted["category_days"]["preference"], 30)
        item = reopened.add("a preference with default expiry", category="preference")
        expiry = datetime.fromisoformat(item["expires_at"])
        self.assertGreater(expiry, datetime.now(timezone.utc) + timedelta(days=29))
        explicit = reopened.add(
            "explicit expiry overrides profile", category="preference",
            expires_at=(datetime.now(timezone.utc) + timedelta(days=5)).isoformat(),
        )
        self.assertLess(datetime.fromisoformat(explicit["expires_at"]), expiry)
        reopened.set_retention_policy("preference", None)
        no_expiry = reopened.add("profile disabled", category="preference")
        self.assertIsNone(no_expiry["expires_at"])
        self.assertIsNone(reopened.get(existing["id"])["expires_at"])

    def test_encrypted_store_rejects_non_boolean_retention_pin_metadata(self):
        with self.assertRaises(ValueError):
            self.store._validate_entries([{
                "id": "x", "created_at": "2026-01-01T00:00:00+00:00",
                "text": "pinned", "retention_pinned": "yes",
            }])

    def test_memory_export_is_versioned_and_excludes_key_material(self):
        facade = CompanionMemory(self.store)
        facade.enable()
        facade.remember("Export this note", category="preference")
        exported = json.loads(facade.export_json().decode("utf-8"))
        self.assertEqual(exported["schema_version"], 1)
        self.assertEqual(exported["memories"][0]["text"], "Export this note")
        self.assertNotIn("key", exported)
        self.assertNotIn("ciphertext", exported)

    def test_memory_retention_pin_persists_and_rejects_invalid_metadata(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "memory.json"
            store = MemoryStore(path)
            item = store.add("keep this", expires_at=(datetime.now(timezone.utc) - timedelta(days=1)).isoformat())
            pinned = store.set_retention_pinned(item["id"], True)
            self.assertTrue(pinned["retention_pinned"])
            self.assertEqual(store.retention_status()[0]["status"], "pinned")
            self.assertEqual(store.delete_expired([item["id"]])["skipped_ids"], [item["id"]])
            reopened = MemoryStore(path)
            self.assertTrue(reopened.list()[0]["retention_pinned"])
            with self.assertRaises(RuntimeError):
                reopened._save([dict(reopened.list()[0], retention_pinned="yes")])
                reopened._load()

    def test_memory_store_rejects_timestamps_that_overflow_utc_normalization(self):
        overflowing = "9999-12-31T23:59:59-14:00"
        cases = (
            {"created_at": overflowing},
            {"created_at": "2026-01-01T00:00:00+00:00", "updated_at": overflowing},
            {"created_at": "2026-01-01T00:00:00+00:00", "expires_at": overflowing},
            {
                "created_at": "2026-01-01T00:00:00+00:00",
                "updated_at": "2026-01-02T00:00:00+00:00",
                "correction_history": [{
                    "text": "Previous fact", "category": "note",
                    "recorded_at": overflowing,
                }],
            },
        )
        with tempfile.TemporaryDirectory() as directory:
            store = MemoryStore(Path(directory) / "memory.json")
            for index, metadata in enumerate(cases):
                entry = {
                    "id": f"overflow-{index}", "text": "A saved fact",
                    "created_at": "2026-01-01T00:00:00+00:00",
                    **metadata,
                }
                store._save([entry])
                with self.subTest(metadata=metadata):
                    with self.assertRaisesRegex(RuntimeError, "invalid lifecycle metadata"):
                        store._load()

    def test_time_aware_memory_metadata_and_expiry_are_non_destructive(self):
        with tempfile.TemporaryDirectory() as directory:
            store = MemoryStore(Path(directory) / "memory.json")
            legacy = {"id": "legacy", "created_at": "2025-01-01T00:00:00+00:00", "text": "legacy entry"}
            store._save([legacy])
            fixed_now = datetime(2026, 1, 1, tzinfo=timezone.utc)
            active = store.add("active preference", category="preference", importance=0.9, expires_at="2026-01-02T00:00:00Z")
            expired = store.add("expired note", importance=0.2, expires_at="2025-12-31T23:59:59+00:00")
            statuses = {item["id"]: item["status"] for item in store.retention_status(now=fixed_now)}
            self.assertEqual(statuses["legacy"], "active")
            self.assertEqual(statuses[active["id"]], "active")
            self.assertEqual(statuses[expired["id"]], "expired")
            before = store.export_all()
            self.assertEqual(len(before), 3)
            self.assertEqual(store.export_all(), before)

    def test_expired_entries_remain_listable_but_are_not_context_candidates(self):
        with tempfile.TemporaryDirectory() as directory:
            store = MemoryStore(Path(directory) / "memory.json")
            facade = CompanionMemory(store)
            facade.enable()
            expired = facade.remember("old expired topic", expires_at="2000-01-01T00:00:00Z")
            active = facade.remember("current active topic", expires_at="2099-01-01T00:00:00Z")
            facade.enable_context()
            self.assertEqual({item["id"] for item in facade.list_memories(limit=10)}, {expired["id"], active["id"]})
            self.assertEqual([item["id"] for item in facade.context_entries(query="", limit=10)], [active["id"]])

    def test_invalid_persisted_metadata_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "memory.json"
            store = MemoryStore(path)
            store._save([{
                "id": "bad", "created_at": "2025-01-01T00:00:00Z",
                "text": "bad metadata", "importance": 2.0,
            }])
            with self.assertRaises(ValueError):
                store.list()

    def test_provenance_and_confidence_are_explicit_and_legacy_safe(self):
        with tempfile.TemporaryDirectory() as directory:
            store = MemoryStore(Path(directory) / "memory.json")
            legacy = {"id": "legacy", "created_at": "2025-01-01T00:00:00+00:00", "text": "old entry"}
            store._save([legacy])
            added = store.add("Owner supplied fact", confidence=0.8)
            status = {row["id"]: row for row in store.retention_status()}
            self.assertEqual(status["legacy"]["provenance"], "legacy_unknown")
            self.assertIsNone(status["legacy"]["confidence"])
            self.assertEqual(status[added["id"]]["provenance"], "owner_explicit")
            self.assertEqual(status[added["id"]]["confidence"], 0.8)
            for confidence in (float("nan"), -0.1, 1.1, True):
                with self.assertRaises(ValueError):
                    store.add("bad confidence", confidence=confidence)
            with self.assertRaises(ValueError):
                store.add("bad provenance", provenance="model_inferred")

    def test_expiry_validation_rejects_naive_and_invalid_timestamps(self):
        with tempfile.TemporaryDirectory() as directory:
            store = MemoryStore(Path(directory) / "memory.json")
            for value in ("2026-01-01T00:00:00", "not-a-date"):
                with self.assertRaises(ValueError):
                    store.add("invalid expiry", expires_at=value)
            for value in (float("nan"), float("inf"), -0.1, 1.1, True):
                with self.assertRaises(ValueError):
                    store.add("invalid importance", importance=value)

    def test_duplicate_candidates_are_bounded_read_only_and_category_scoped(self):
        facade = CompanionMemory(self.store)
        facade.enable()
        first = facade.remember("User prefers concise technical explanations", category="preference")
        second = facade.remember("User prefers concise technical explanations please", category="preference")
        facade.remember("User prefers concise technical explanations", category="note")
        before = self.store.export_all()
        candidates = facade.duplicate_candidates(threshold=0.75, limit=20)
        self.assertEqual(len(candidates), 1)
        self.assertEqual({candidates[0]["left_id"], candidates[0]["right_id"]}, {first["id"], second["id"]})
        self.assertGreaterEqual(candidates[0]["similarity"], 0.75)
        self.assertEqual(self.store.export_all(), before)
        with self.assertRaises(ValueError):
            facade.duplicate_candidates(threshold=0.49)
        with self.assertRaises(ValueError):
            facade.duplicate_candidates(limit=1)
    def test_contradiction_candidates_are_conservative_read_only_and_category_scoped(self):
        with tempfile.TemporaryDirectory() as directory:
            store = MemoryStore(Path(directory) / "memory.json")
            facade = CompanionMemory(store)
            positive = store.add("I prefer tea every morning", category="preference")
            negative = store.add("I do not prefer tea every morning", category="preference")
            store.add("I prefer tea every morning", category="note")
            before = store.export_all()
            candidates = facade.contradiction_candidates(min_overlap=0.5, limit=20)
            self.assertEqual(len(candidates), 1)
            candidate = candidates[0]
            self.assertEqual({candidate["left_id"], candidate["right_id"]}, {positive["id"], negative["id"]})
            self.assertIn("negation_polarity", candidate["signals"])
            self.assertNotIn("text", candidate)
            self.assertEqual(store.export_all(), before)

    def test_contradiction_candidates_detect_opposing_terms_and_numeric_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            store = MemoryStore(Path(directory) / "memory.json")
            store.add("I prefer tea in the morning", category="preference")
            store.add("I avoid tea in the morning", category="preference")
            store.add("My daily target is 2 cups of tea", category="note")
            store.add("My daily target is 4 cups of tea", category="note")
            candidates = store.contradiction_candidates(min_overlap=0.5, limit=20)
            self.assertEqual(len(candidates), 2)
            signals = [set(item["signals"]) for item in candidates]
            self.assertIn({"opposing_terms"}, signals)
            self.assertIn({"different_numeric_values"}, signals)

    def test_contradiction_candidate_validation_and_low_overlap_suppression(self):
        with tempfile.TemporaryDirectory() as directory:
            store = MemoryStore(Path(directory) / "memory.json")
            store.add("I like tea")
            store.add("I do not like completely unrelated astronomy")
            self.assertEqual(store.contradiction_candidates(), [])
            with self.assertRaises(ValueError):
                store.contradiction_candidates(min_overlap=0.2)
            with self.assertRaises(ValueError):
                store.contradiction_candidates(limit=1)

    def test_forget_deletes_only_the_exact_memory_and_removes_it_from_context(self):
        facade = CompanionMemory(self.store)
        first = self.store.add("first private preference", category="preference")
        second = self.store.add("second private lesson", category="lesson")
        facade.enable_context()
        self.assertEqual(len(facade.context_entries(query="private", limit=10)), 2)
        self.assertTrue(facade.forget(first["id"]))
        self.assertFalse(facade.forget(first["id"]))
        self.assertIsNone(self.store.get(first["id"]))
        self.assertEqual(self.store.get(second["id"])["text"], "second private lesson")
        remaining = facade.context_entries(query="private", limit=10)
        self.assertEqual([entry["text"] for entry in remaining], ["second private lesson"])

    def test_forget_rejects_unbounded_memory_identifier(self):
        facade = CompanionMemory(self.store)
        with self.assertRaises(ValueError):
            facade.forget("x" * 129)

    def test_correction_keeps_memory_id_and_context_uses_corrected_value(self):
        facade = CompanionMemory(self.store)
        saved = self.store.add("old preference")
        facade.enable()
        facade.enable_context()
        corrected = facade.correct(saved["id"], "new preference", category="preference")
        self.assertEqual(corrected["id"], saved["id"])
        self.assertEqual(corrected["created_at"], saved["created_at"])
        self.assertEqual(corrected["text"], "new preference")
        self.assertEqual(
            [entry["text"] for entry in facade.context_entries(query="preference", limit=10)],
            ["new preference"],
        )

    def test_memory_correction_requires_explicit_consent(self):
        facade = CompanionMemory(self.store)
        created = self.store.add("Original")
        with self.assertRaises(MemoryConsentError):
            facade.correct(created["id"], "Corrected")
        facade.enable()
        corrected = facade.correct(created["id"], "Corrected", category="lesson")
        self.assertEqual(corrected["text"], "Corrected")
        self.assertEqual(corrected["category"], "lesson")

    def test_round_trip_is_encrypted_and_key_is_outside_file(self):
        saved = self.store.add("private memory")
        raw = self.path.read_text(encoding="utf-8")
        self.assertNotIn("private memory", raw)
        self.assertNotIn(base64.b64decode(self.keyring.get_password("yuki-companion-memory", "default")).hex(), raw)
        reopened = EncryptedMemoryStore(self.path, keyring_module=self.keyring, aesgcm_class=self.aesgcm)
        self.assertEqual(reopened.list()[0]["id"], saved["id"])
        self.assertEqual(reopened.list()[0]["text"], "private memory")

    def test_tampering_fails_closed_and_preserves_ciphertext(self):
        self.store.add("do not lose me")
        envelope = json.loads(self.path.read_text(encoding="utf-8"))
        envelope["ciphertext"] = base64.b64encode(b"x" * 64).decode("ascii")
        self.path.write_text(json.dumps(envelope), encoding="utf-8")
        tampered = self.path.read_text(encoding="utf-8")
        with self.assertRaisesRegex(RuntimeError, "authentication failed"):
            self.store.list()
        self.assertEqual(self.path.read_text(encoding="utf-8"), tampered)

    def test_existing_ciphertext_without_key_does_not_create_replacement_key(self):
        self.store.add("preserve encrypted history")
        original = self.path.read_bytes()
        self.keyring.values.clear()
        with self.assertRaisesRegex(RuntimeError, "Could not safely access"):
            EncryptedMemoryStore(
                self.path, keyring_module=self.keyring, aesgcm_class=self.aesgcm,
            )
        self.assertEqual(self.keyring.values, {})
        self.assertEqual(self.path.read_bytes(), original)

    def test_profile_scoped_keys_are_isolated(self):
        with tempfile.TemporaryDirectory() as directory:
            first_path = Path(directory) / "one.enc.json"
            second_path = Path(directory) / "two.enc.json"
            first = EncryptedMemoryStore(
                first_path, keyring_module=self.keyring, aesgcm_class=self.aesgcm,
                keyring_account="profile:one",
            )
            second = EncryptedMemoryStore(
                second_path, keyring_module=self.keyring, aesgcm_class=self.aesgcm,
                keyring_account="profile:two",
            )
            first.add("first profile secret")
            second.add("second profile secret")
            first_key = self.keyring.get_password("yuki-companion-memory", "profile:one")
            second_key = self.keyring.get_password("yuki-companion-memory", "profile:two")
            self.assertNotEqual(first_key, second_key)
            self.assertEqual(
                EncryptedMemoryStore(
                    first_path, keyring_module=self.keyring, aesgcm_class=self.aesgcm,
                    keyring_account="profile:one",
                ).list()[0]["text"],
                "first profile secret",
            )
            with self.assertRaisesRegex(RuntimeError, "authentication failed"):
                EncryptedMemoryStore(
                    first_path, keyring_module=self.keyring, aesgcm_class=self.aesgcm,
                    keyring_account="profile:two",
                ).list()

    def test_existing_legacy_key_is_migrated_to_profile_account_without_changing_ciphertext(self):
        legacy = EncryptedMemoryStore(
            self.path, keyring_module=self.keyring, aesgcm_class=self.aesgcm,
        )
        legacy.add("preserve old memory")
        original = self.path.read_bytes()
        legacy_key = self.keyring.get_password("yuki-companion-memory", "default")
        migrated = EncryptedMemoryStore(
            self.path, keyring_module=self.keyring, aesgcm_class=self.aesgcm,
            keyring_account="profile:existing",
        )
        self.assertEqual(
            self.keyring.get_password("yuki-companion-memory", "profile:existing"),
            legacy_key,
        )
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(migrated.list()[0]["text"], "preserve old memory")

    def test_existing_memory_without_legacy_or_profile_key_still_fails_closed(self):
        self.path.write_text('{"version":1,"nonce":"AAAAAAAAAAAAAAAA","ciphertext":"AAAAAAAAAAAAAAAAAAAAAA=="}')
        # setUp creates the default account for the fixture initial empty store.
        # Clear it to model a genuinely missing legacy and profile key.
        self.keyring.values.clear()
        with self.assertRaisesRegex(RuntimeError, "Could not safely access"):
            EncryptedMemoryStore(
                self.path, keyring_module=self.keyring, aesgcm_class=self.aesgcm,
                keyring_account="profile:missing",
            )
        self.assertNotIn(("yuki-companion-memory", "profile:missing"), self.keyring.values)

    def test_invalid_keyring_backend_fails_closed(self):
        keyring = FakeKeyring()
        keyring.backend.priority = 0
        with self.assertRaisesRegex(RuntimeError, "secure operating-system keyring"):
            EncryptedMemoryStore(self.path, keyring_module=keyring, aesgcm_class=self.aesgcm)


    def test_review_dismissal_is_encrypted_and_survives_store_restart(self):
        left = self.store.add("left review candidate")
        right = self.store.add("right review candidate")
        self.assertTrue(self.store.dismiss_review_pair(left["id"], right["id"]))
        self.assertFalse(self.store.dismiss_review_pair(right["id"], left["id"]))
        sidecar = self.path.with_name(self.path.name + ".review.enc")
        raw = sidecar.read_text(encoding="utf-8")
        self.assertNotIn(left["id"], raw)
        self.assertNotIn(right["id"], raw)
        reopened = EncryptedMemoryStore(
            self.path, keyring_module=self.keyring, aesgcm_class=self.aesgcm,
        )
        self.assertEqual(
            reopened.dismissed_review_pairs(),
            {tuple(sorted((left["id"], right["id"])))},
        )

    def test_review_dismissal_history_is_encrypted_timestamped_and_persistent(self):
        left = self.store.add("history left memory")
        right = self.store.add("history right memory")
        self.store.dismiss_review_pair(left["id"], right["id"])
        history = self.store.review_dismissal_history()
        self.assertEqual(len(history), 1)
        self.assertEqual(set(history[0]), {"left_id", "right_id", "dismissed_at"})
        self.assertNotEqual(history[0]["dismissed_at"], "unknown")
        sidecar = self.path.with_name(self.path.name + ".review.enc")
        serialized = sidecar.read_text(encoding="utf-8")
        self.assertNotIn(left["id"], serialized)
        self.assertNotIn(right["id"], serialized)
        reopened = EncryptedMemoryStore(
            self.path, keyring_module=self.keyring, aesgcm_class=self.aesgcm,
        )
        self.assertEqual(reopened.review_dismissal_history(), history)

    def test_review_dismissal_history_reads_legacy_entries_without_timestamp(self):
        left = self.store.add("legacy left")
        right = self.store.add("legacy right")
        pair = sorted((left["id"], right["id"]))
        nonce = os.urandom(12)
        ciphertext = self.store._aesgcm(self.store._key).encrypt(
            nonce, json.dumps([pair]).encode("utf-8"),
            _AAD + b":review-dismissals:v1",
        )
        envelope = {
            "version": 1,
            "nonce": base64.b64encode(nonce).decode("ascii"),
            "ciphertext": base64.b64encode(ciphertext).decode("ascii"),
        }
        sidecar = self.path.with_name(self.path.name + ".review.enc")
        sidecar.write_text(json.dumps(envelope), encoding="utf-8")
        self.assertEqual(self.store.review_dismissal_history()[0]["dismissed_at"], "unknown")
        self.assertIn(tuple(pair), self.store.dismissed_review_pairs())

    def test_review_dismissal_can_be_restored_after_restart(self):
        left = self.store.add("left review candidate")
        right = self.store.add("right review candidate")
        self.store.dismiss_review_pair(left["id"], right["id"])
        reopened = EncryptedMemoryStore(
            self.path, keyring_module=self.keyring, aesgcm_class=self.aesgcm,
        )
        self.assertTrue(reopened.restore_review_pair(right["id"], left["id"]))
        self.assertFalse(reopened.restore_review_pair(left["id"], right["id"]))
        self.assertEqual(reopened.dismissed_review_pairs(), set())

    def test_encrypted_review_dismissal_rejects_tampered_sidecar(self):
        left = self.store.add("left")
        right = self.store.add("right")
        self.store.dismiss_review_pair(left["id"], right["id"])
        sidecar = self.path.with_name(self.path.name + ".review.enc")
        envelope = json.loads(sidecar.read_text(encoding="utf-8"))
        envelope["ciphertext"] = base64.b64encode(b"x" * 64).decode("ascii")
        sidecar.write_text(json.dumps(envelope), encoding="utf-8")
        with self.assertRaises(RuntimeError):
            self.store.dismissed_review_pairs()


    def test_portable_backup_file_reader_rejects_symlink_sidecar(self):
        from companion.secure_memory import _read_bounded_regular_file

        sidecar = self.path.with_name(self.path.name + ".retention.enc")
        external = self.path.with_name("external-retention.enc")
        external.write_text("not a sidecar", encoding="utf-8")
        try:
            sidecar.symlink_to(external)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks unavailable")
        with self.assertRaises((OSError, ValueError)):
            _read_bounded_regular_file(sidecar, 16_384)


    def test_explicit_supersession_links_records_without_deleting_history(self):
        with tempfile.TemporaryDirectory() as directory:
            store = MemoryStore(Path(directory) / "memory.json")
            old = store.add("My office is in London")
            new = store.add("My office is in Manchester")
            relation = store.supersede(old["id"], new["id"])
            self.assertEqual(relation["superseded_id"], old["id"])
            self.assertEqual(relation["superseding_id"], new["id"])
            self.assertEqual(store.get(old["id"])["superseded_by"], new["id"])
            self.assertEqual(store.get(new["id"])["supersedes"], old["id"])
            self.assertEqual(store.get(old["id"])["text"], "My office is in London")

    def test_supersession_rejects_conflicting_existing_link(self):
        with tempfile.TemporaryDirectory() as directory:
            store = MemoryStore(Path(directory) / "memory.json")
            old = store.add("Old fact")
            first = store.add("First replacement")
            second = store.add("Second replacement")
            store.supersede(old["id"], first["id"])
            with self.assertRaisesRegex(ValueError, "different superseding record"):
                store.supersede(old["id"], second["id"])
            self.assertEqual(store.get(old["id"])["superseded_by"], first["id"])


    def test_retriever_cannot_mutate_canonical_snapshot_or_nested_metadata(self):
        saved = self.store.add("canonical provider note")
        saved = self.store.update(saved["id"], "canonical provider note revised")

        class MutatingRetriever:
            def search(self, query, *, entries, limit):
                entries[0]["text"] = "forged provider text"
                entries[0]["correction_history"][0]["text"] = "forged history"
                entries[0]["metadata"] = {"forged": True}
                return [{"id": saved["id"], "text": "untrusted result text", "metadata": {"x": 1}}]

        memory = CompanionMemory(store=self.store, retriever=MutatingRetriever())
        memory.enable_context()
        result = memory.context_entries(query="canonical provider")
        self.assertEqual(result[0]["text"], "canonical provider note revised")
        self.assertEqual(result[0]["correction_history"][0]["text"], "canonical provider note")
        self.assertNotIn("metadata", result[0])
        self.assertEqual(self.store.get(saved["id"])["text"], "canonical provider note revised")

    def test_retriever_integrity_errors_are_not_hidden_by_lexical_fallback(self):
        saved = self.store.add("canonical provider note")
        cases = (
            [{"id": "unknown-memory-id"}],
            [{"id": saved["id"]}, {"id": saved["id"]}],
            [{"id": saved["id"]}, {"id": saved["id"] + "-other"}],
            {"id": saved["id"]},
            [None],
        )
        for rows in cases:
            class InvalidRetriever:
                def search(self, query, *, entries, limit):
                    return rows

            memory = CompanionMemory(store=self.store, retriever=InvalidRetriever())
            memory.enable_context()
            with self.subTest(rows=rows):
                from companion.memory_consent import MemoryRetrievalIntegrityError
                with self.assertRaises(MemoryRetrievalIntegrityError):
                    memory.context_entries(query="canonical provider")

    def test_retriever_receives_only_minimal_entry_fields(self):
        saved = self.store.add("minimal provider projection")
        observed = {}

        class InspectingRetriever:
            def search(self, query, *, entries, limit):
                observed["keys"] = set(entries[0])
                observed["id"] = entries[0]["id"]
                return [{"id": saved["id"]}]

        memory = CompanionMemory(store=self.store, retriever=InspectingRetriever())
        memory.enable_context()
        result = memory.context_entries(query="minimal provider")
        self.assertEqual(observed["keys"], {"id", "text", "category", "created_at"})
        self.assertEqual(observed["id"], saved["id"])
        self.assertEqual(result[0]["id"], saved["id"])

    def test_oversized_provider_snapshot_skips_plugin_and_uses_lexical_fallback(self):
        for index in range(70):
            self.store.add("budgettoken " + (str(index % 10) * 3900))
        calls = []

        class MustNotRunRetriever:
            def search(self, query, *, entries, limit):
                calls.append(True)
                raise AssertionError("oversized provider input must be skipped")

        memory = CompanionMemory(store=self.store, retriever=MustNotRunRetriever())
        memory.enable_context()
        results = memory.context_entries(query="budgettoken", limit=3)
        self.assertEqual(calls, [])
        self.assertEqual(len(results), 3)
        self.assertTrue(all("budgettoken" in item["text"] for item in results))

    def test_retriever_operational_failure_uses_bounded_lexical_fallback(self):
        self.store.add("canonical provider note")

        class UnavailableRetriever:
            def search(self, query, *, entries, limit):
                raise RuntimeError("provider unavailable")

        memory = CompanionMemory(store=self.store, retriever=UnavailableRetriever())
        memory.enable_context()
        self.assertEqual(
            [item["text"] for item in memory.context_entries(query="canonical provider")],
            ["canonical provider note"],
        )

    def test_consent_revocation_waits_for_inflight_persistent_memory_write(self):
        import threading

        entered = threading.Event()
        release = threading.Event()
        disabled = threading.Event()

        class BlockingStore:
            def __init__(self):
                self.inner = MemoryStore(Path(self.temp.name) / "blocking-memory.json")

            def add(self, *args, **kwargs):
                entered.set()
                if not release.wait(2):
                    raise AssertionError("write test timed out")
                return self.inner.add(*args, **kwargs)

        memory = CompanionMemory(store=BlockingStore())
        memory.enable()
        write_errors = []

        def write():
            try:
                memory.remember("write authorized before revocation")
            except Exception as exc:
                write_errors.append(exc)

        writer = threading.Thread(target=write)
        writer.start()
        self.assertTrue(entered.wait(1))

        def revoke():
            memory.disable()
            disabled.set()

        revoker = threading.Thread(target=revoke)
        revoker.start()
        self.assertFalse(disabled.wait(0.05))
        release.set()
        writer.join(1)
        revoker.join(1)
        self.assertFalse(write_errors)
        self.assertTrue(disabled.is_set())
        with self.assertRaises(MemoryConsentError):
            memory.remember("write after revocation")


if __name__ == "__main__":
    unittest.main()

    def test_context_retrieval_excludes_expired_archived_and_superseded_records_before_ranking(self):
        from datetime import datetime, timedelta, timezone

        with tempfile.TemporaryDirectory() as directory:
            store = MemoryStore(Path(directory) / "memory.json")
            expired = store.add(
                "deployment region east", expires_at=(
                    datetime.now(timezone.utc) - timedelta(days=1)
                ).isoformat(),
            )
            archived = store.add("deployment region west")
            replacement = store.add("deployment region central")
            store.supersede(archived["id"], replacement["id"])
            raw = store.export_all()
            for item in raw:
                if item["id"] == replacement["id"]:
                    item["archived"] = True
                    item["archived_at"] = datetime.now(timezone.utc).isoformat()
            store._save(raw)

            memory = CompanionMemory(store=store)
            memory.enable_context()
            self.assertEqual(
                memory.context_entries(query="deployment region", limit=10), [],
            )
            self.assertEqual(store.get(expired["id"])["text"], "deployment region east")

    def test_context_retrieval_rejects_malformed_archive_metadata(self):
        with tempfile.TemporaryDirectory() as directory:
            store = MemoryStore(Path(directory) / "memory.json")
            item = store.add("A saved fact")
            raw = store.export_all()
            raw[0]["archived"] = "yes"
            store._save(raw)
            memory = CompanionMemory(store=store)
            memory.enable_context()
            with self.assertRaisesRegex(ValueError, "archive metadata"):
                memory.context_entries(query="saved fact")

    def test_revoked_context_consent_returns_no_saved_records(self):
        with tempfile.TemporaryDirectory() as directory:
            store = MemoryStore(Path(directory) / "memory.json")
            store.add("owner private note")
            memory = CompanionMemory(store=store)
            memory.enable_context()
            self.assertEqual(len(memory.context_entries(query="private note")), 1)
            memory.disable_context()
            self.assertEqual(memory.context_entries(query="private note"), [])
