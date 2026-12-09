import asyncio
import json
import tempfile
from datetime import datetime, timedelta, timezone
import unittest
from pathlib import Path
from types import SimpleNamespace

from api.memory_management import AuthenticatedMemoryManagementAPI
from automation.specialist_tool_audit import SpecialistToolAuditStore
from companion.memory_consent import CompanionMemory
from companion.memory import MemoryStore


class FakeAuth:
    def resolve_session(self, token):
        if token == "owner":
            return SimpleNamespace(user_id="owner-private-123")
        if token == "other":
            return SimpleNamespace(user_id="other-private-456")
        return None


class MemoryManagementAPITests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.memory = CompanionMemory(MemoryStore(Path(self.tmp.name) / "memory.json"))
        self.other_memory = CompanionMemory(MemoryStore(Path(self.tmp.name) / "other-memory.json"))
        self.owner_memories = {
            "owner-private-123": self.memory,
            "other-private-456": self.other_memory,
        }
        self.audit = SpecialistToolAuditStore(str(Path(self.tmp.name) / "audit.sqlite"))
        self.app = AuthenticatedMemoryManagementAPI(
            None, FakeAuth(), self.owner_memories.__getitem__, self.audit,
        )

    def request(self, method, path, *, token="owner", body=None, query=b""):
        # ASGI separates the URL path from its query string; keep test requests
        # faithful to the server contract even when callers pass a full URL path.
        if "?" in path:
            path, raw_query = path.split("?", 1)
            query = raw_query.encode("ascii") if not query else query
        messages = [{"type": "http.request", "body": json.dumps(body or {}).encode(), "more_body": False}]
        sent = []
        async def receive():
            return messages.pop(0)
        async def send(message):
            sent.append(message)
        asyncio.run(self.app({
            "type": "http", "method": method, "path": path, "query_string": query,
            "headers": [(b"authorization", f"Bearer {token}".encode())],
        }, receive, send))
        return sent[0]["status"], json.loads(sent[1].get("body", b"{}") or b"{}")

    def test_owner_identity_consent_list_correct_export_and_delete(self):
        self.assertEqual(self.request("GET", "/v1/memory", token="missing")[0], 401)
        status, result = self.request("POST", "/v1/memory/consent", body={"enabled": True, "context_enabled": True})
        self.assertEqual(status, 200)
        saved = self.memory.remember("Private preference", category="preference")
        status, result = self.request("GET", "/v1/memory")
        self.assertEqual(status, 200)
        self.assertEqual(result["memories"][0]["text"], "Private preference")
        status, result = self.request("PATCH", "/v1/memory/" + saved["id"], body={"text": "Corrected preference"})
        self.assertEqual(status, 200)
        self.assertEqual(result["memory"]["text"], "Corrected preference")
        status, result = self.request("GET", "/v1/memory/export")
        self.assertEqual(status, 200)
        self.assertEqual(result["schema_version"], 1)
        self.assertEqual(result["memories"][0]["text"], "Corrected preference")
        status, result = self.request("DELETE", "/v1/memory/" + saved["id"] + "/delete")
        self.assertEqual(status, 200)
        self.assertTrue(result["deleted"])

    def test_authenticated_owner_cannot_select_or_read_another_owner_memory(self):
        self.memory.enable()
        self.memory.remember("Owner one only")
        status, _ = self.request("GET", "/v1/memory", token="other")
        self.assertEqual(status, 200)
        self.assertEqual(self.other_memory.list_memories(), [])
        status, _ = self.request("GET", "/v1/memory", query=b"owner_id=owner-private-123")
        self.assertEqual(status, 400)

    def test_bulk_delete_requires_exact_confirmation_and_audits_only_digests(self):
        self.memory.enable()
        self.memory.remember("Highly private memory text")
        self.assertEqual(self.request("POST", "/v1/memory/clear", body={"confirmation": "yes"})[0], 400)
        status, result = self.request("POST", "/v1/memory/clear", body={"confirmation": "DELETE_ALL_MEMORIES"})
        self.assertEqual(status, 200)
        self.assertEqual(result["deleted_count"], 1)
        events = self.audit.list_events(limit=20)
        serialized = json.dumps([event["payload"] for event in events])
        self.assertNotIn("Highly private memory text", serialized)
        self.assertNotIn("owner-private-123", serialized)
        self.assertTrue(all("owner_digest" in event["payload"] for event in events))

    def test_invalid_context_consent_is_rejected_before_state_change(self):
        self.memory.enable()
        status, _ = self.request(
            "POST", "/v1/memory/consent",
            body={"enabled": False, "context_enabled": True},
        )
        self.assertEqual(status, 400)
        self.assertTrue(self.memory.enabled)

    def test_owner_review_candidates_and_pair_inspection_are_authenticated_read_only(self):
        self.memory.enable()
        left = self.memory.remember("I prefer tea every morning", category="preference")
        right = self.memory.remember("I do not prefer tea every morning", category="preference")
        before = self.memory.list_memories(limit=20)
        status, result = self.request("GET", "/v1/memory/review")
        self.assertEqual(status, 200)
        self.assertEqual(len(result["contradictions"]), 1)
        candidate = result["contradictions"][0]
        self.assertNotIn("text", candidate)
        path = "/v1/memory/review/" + candidate["left_id"] + "/" + candidate["right_id"]
        status, inspected = self.request("GET", path)
        self.assertEqual(status, 200)
        self.assertEqual({item["id"] for item in inspected["memories"]}, {left["id"], right["id"]})
        self.assertEqual(self.memory.list_memories(limit=20), before)
        status, _ = self.request("GET", path, token="other")
        # Pair IDs from another owner must not reveal whether those records exist.
        self.assertEqual(status, 404)
        self.assertEqual(self.other_memory.list_memories(), [])
        serialized_audit = json.dumps([event["payload"] for event in self.audit.list_events(limit=50)])
        self.assertNotIn("I prefer tea", serialized_audit)

    def test_correction_requires_explicit_write_consent(self):
        saved = self.memory._store.add("Existing note")
        status, _ = self.request("PATCH", "/v1/memory/" + saved["id"], body={"text": "Changed"})
        self.assertEqual(status, 403)
        self.assertEqual(self.memory.list_memories()[0]["text"], "Existing note")


    def test_owner_correction_updates_memory_with_consent_and_audits_only_digest(self):
        saved = self.memory._store.add("Old private note")
        self.request("POST", "/v1/memory/consent", body={"enabled": True})
        status, result = self.request(
            "PATCH", "/v1/memory/" + saved["id"],
            body={"text": "Corrected private note", "category": "lesson"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(result["memory"]["text"], "Corrected private note")
        self.assertEqual(result["memory"]["category"], "lesson")
        self.assertEqual(result["memory"]["provenance"], "owner_confirmed")
        serialized = json.dumps([event["payload"] for event in self.audit.list_events(limit=20)])
        self.assertNotIn("Old private note", serialized)
        self.assertNotIn("Corrected private note", serialized)

    def test_review_dismissal_rejects_unknown_pair(self):
        status, result = self.request(
            "POST", "/v1/memory/review/not-a-real-id/another-missing-id/dismiss"
        )
        self.assertEqual(status, 404)
        self.assertEqual(result["error"], "not_found")


    def test_owner_confirmation_requires_consent_and_is_audited_without_text(self):
        saved = self.memory._store.add("A private fact to confirm")
        path = "/v1/memory/" + saved["id"] + "/confirm"
        status, _ = self.request("POST", path)
        self.assertEqual(status, 403)
        self.assertEqual(self.memory.list_memories()[0]["provenance"], "owner_explicit")
        self.request("POST", "/v1/memory/consent", body={"enabled": True})
        status, result = self.request("POST", path)
        self.assertEqual(status, 200)
        self.assertEqual(result["memory"]["provenance"], "owner_confirmed")
        self.assertEqual(result["memory"]["confidence"], 1.0)
        self.assertEqual(result["memory"]["text"], "A private fact to confirm")
        events = self.audit.list_events(limit=20)
        serialized = json.dumps([event["payload"] for event in events])
        self.assertNotIn("A private fact to confirm", serialized)
        self.assertTrue(any(event["payload"].get("action") == "confirm" for event in events))


    def test_retention_preview_is_read_only_and_cleanup_revalidates_expiry(self):
        self.memory.enable()
        expired = self.memory.remember(
            "expired private memory", expires_at=(datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
        )
        active = self.memory.remember(
            "active private memory", expires_at=(datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
        )
        status, preview = self.request("GET", "/v1/memory/retention")
        self.assertEqual(status, 200)
        self.assertEqual({item["id"] for item in preview["entries"] if item["status"] == "expired"}, {expired["id"]})
        status, result = self.request("POST", "/v1/memory/retention/cleanup", body={
            "memory_ids": [expired["id"], active["id"]],
            "confirmation": "DELETE_EXPIRED_MEMORIES",
        })
        self.assertEqual(status, 200)
        self.assertEqual(result, {"deleted_count": 1, "skipped_count": 1})
        remaining = {item["id"] for item in self.memory.list_memories(limit=20)}
        self.assertNotIn(expired["id"], remaining)
        self.assertIn(active["id"], remaining)
        events = self.audit.list_events(limit=20)
        serialized = json.dumps([event["payload"] for event in events])
        self.assertNotIn("expired private memory", serialized)

    def test_expired_memory_pin_survives_cleanup_until_owner_unpins_it(self):
        self.memory.enable()
        expired = self.memory.remember(
            "owner-pinned memory", expires_at=(datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
        )
        status, result = self.request("POST", f"/v1/memory/{expired['id']}/retention-pin", body={"pinned": True})
        self.assertEqual(status, 200)
        self.assertTrue(result["retention_pinned"])
        status, preview = self.request("GET", "/v1/memory/retention")
        self.assertEqual(status, 200)
        row = next(item for item in preview["entries"] if item["id"] == expired["id"])
        self.assertEqual(row["status"], "pinned")
        status, result = self.request("POST", "/v1/memory/retention/cleanup", body={
            "memory_ids": [expired["id"]], "confirmation": "DELETE_EXPIRED_MEMORIES",
        })
        self.assertEqual(status, 200)
        self.assertEqual(result, {"deleted_count": 0, "skipped_count": 1})
        self.assertEqual(len(self.memory.list_memories()), 1)
        status, result = self.request("POST", f"/v1/memory/{expired['id']}/retention-pin", body={"pinned": False})
        self.assertEqual(status, 200)
        status, result = self.request("POST", "/v1/memory/retention/cleanup", body={
            "memory_ids": [expired["id"]], "confirmation": "DELETE_EXPIRED_MEMORIES",
        })
        self.assertEqual(status, 200)
        self.assertEqual(result, {"deleted_count": 1, "skipped_count": 0})

    def test_retention_pin_requires_boolean_and_existing_owner_memory(self):
        self.memory.enable()
        item = self.memory.remember("pin validation")
        status, result = self.request("POST", f"/v1/memory/{item['id']}/retention-pin", body={"pinned": "true"})
        self.assertEqual(status, 400)
        self.assertEqual(self.request("POST", "/v1/memory/missing/retention-pin", body={"pinned": True})[0], 404)

    def test_retention_cleanup_requires_exact_confirmation_and_bounded_ids(self):
        self.memory.enable()
        item = self.memory.remember("keep this memory")
        status, result = self.request("POST", "/v1/memory/retention/cleanup", body={
            "memory_ids": [item["id"]], "confirmation": "yes",
        })
        self.assertEqual(status, 400)
        self.assertEqual(result["error"], "explicit_confirmation_required")
        self.assertEqual(len(self.memory.list_memories()), 1)

    def test_retention_policy_fails_closed_without_encrypted_owner_storage(self):
        status, result = self.request("GET", "/v1/memory/retention/policy")
        self.assertEqual(status, 503)
        self.assertEqual(result["error"], "memory_management_unavailable")

    def test_review_history_fails_closed_when_memory_backend_is_not_encrypted(self):
        path = "/v1/memory/review/history?limit=25"
        status, result = self.request("GET", path)
        self.assertEqual(status, 503)
        self.assertEqual(result["error"], "memory_management_unavailable")

    def test_restore_fails_closed_when_memory_backend_is_not_encrypted(self):
        self.memory.enable()
        left = self.memory.remember("A review preference", category="preference")
        right = self.memory.remember("A different review preference", category="preference")
        path = "/v1/memory/review/" + left["id"] + "/" + right["id"] + "/restore"
        status, result = self.request("POST", path)
        self.assertEqual(status, 503)
        self.assertEqual(result["error"], "memory_management_unavailable")

    def test_dismissal_fails_closed_when_memory_backend_is_not_encrypted(self):
        self.memory.enable()
        left = self.memory.remember("I prefer tea each morning", category="preference")
        right = self.memory.remember("I do not prefer tea each morning", category="preference")
        path = "/v1/memory/review/" + left["id"] + "/" + right["id"] + "/dismiss"
        status, result = self.request("POST", path)
        self.assertEqual(status, 503)
        self.assertEqual(result["error"], "memory_management_unavailable")
        self.assertIsNotNone(self.memory.inspect_pair(left["id"], right["id"]))
        events = self.audit.list_events(limit=20)
        serialized = json.dumps([event["payload"] for event in events])
        self.assertNotIn("I prefer tea each morning", serialized)


    def test_memory_crud_rejects_noncanonical_identifiers(self):
        saved = self.memory._store.add("canonical identifier test")
        invalid_ids = (" " + saved["id"], saved["id"] + " ", saved["id"] + "\n", "")
        operations = (
            lambda value: self.memory._store.get(value),
            lambda value: self.memory._store.update(value, "changed"),
            lambda value: self.memory._store.confirm(value),
            lambda value: self.memory._store.delete(value),
            lambda value: self.memory._store.set_retention_pinned(value, True),
        )
        for invalid in invalid_ids:
            for operation in operations:
                with self.subTest(identifier=repr(invalid)):
                    with self.assertRaises(ValueError):
                        operation(invalid)
        self.assertEqual(self.memory._store.get(saved["id"])["text"], "canonical identifier test")

    def test_expired_cleanup_rejects_noncanonical_and_control_character_ids(self):
        saved = self.memory._store.add("cleanup identifier test")
        for invalid in (" " + saved["id"], saved["id"] + "\t", saved["id"] + "\x7f"):
            with self.subTest(identifier=repr(invalid)):
                with self.assertRaises(ValueError):
                    self.memory._store.delete_expired([invalid])
        self.assertIsNotNone(self.memory._store.get(saved["id"]))

    def test_expired_cleanup_rejects_non_string_identifiers_as_value_errors(self):
        for invalid in (["nested"], {"nested": "id"}, None, 7):
            with self.subTest(identifier=repr(invalid)):
                with self.assertRaises(ValueError):
                    self.memory._store.delete_expired([invalid])


    def test_deleting_middle_memory_splices_supersession_lineage(self):
        first = self.memory._store.add("first revision")
        middle = self.memory._store.add("middle revision")
        last = self.memory._store.add("last revision")
        self.memory._store.supersede(first["id"], middle["id"])
        self.memory._store.supersede(middle["id"], last["id"])

        self.assertTrue(self.memory._store.delete(middle["id"]))
        records = {entry["id"]: entry for entry in self.memory._store.list()}
        self.assertEqual(records[first["id"]]["superseded_by"], last["id"])
        self.assertEqual(records[last["id"]]["supersedes"], first["id"])
        self.assertNotIn(middle["id"], records)

    def test_expired_cleanup_splices_supersession_lineage(self):
        now = datetime(2026, 12, 9, tzinfo=timezone.utc)
        first = self.memory._store.add("first retained revision")
        expired = self.memory._store.add(
            "expired middle revision", expires_at=(now - timedelta(days=1)).isoformat()
        )
        last = self.memory._store.add("last retained revision")
        self.memory._store.supersede(first["id"], expired["id"])
        self.memory._store.supersede(expired["id"], last["id"])

        result = self.memory._store.delete_expired([expired["id"]], now=now)
        self.assertEqual(result["deleted_ids"], [expired["id"]])
        records = {entry["id"]: entry for entry in self.memory._store.list()}
        self.assertEqual(records[first["id"]]["superseded_by"], last["id"])
        self.assertEqual(records[last["id"]]["supersedes"], first["id"])

    def test_supersession_graph_rejects_nonreciprocal_persisted_links(self):
        older = self.memory._store.add("older preference")
        newer = self.memory._store.add("newer preference")
        records = self.memory._store.export_all()
        records[0]["superseded_by"] = newer["id"]
        self.memory._store._save(records)
        with self.assertRaisesRegex(RuntimeError, "non-reciprocal supersession"):
            self.memory._store.list()

    def test_supersession_graph_rejects_reciprocal_cycles(self):
        first = self.memory._store.add("first preference")
        second = self.memory._store.add("second preference")
        records = self.memory._store.export_all()
        records[0]["supersedes"] = second["id"]
        records[0]["superseded_by"] = second["id"]
        records[1]["supersedes"] = first["id"]
        records[1]["superseded_by"] = first["id"]
        self.memory._store._save(records)
        with self.assertRaisesRegex(RuntimeError, "circular supersession"):
            self.memory._store.list()

    def test_supersession_graph_accepts_a_valid_multi_revision_chain(self):
        first = self.memory._store.add("first preference")
        second = self.memory._store.add("second preference")
        third = self.memory._store.add("third preference")
        self.assertIsNotNone(self.memory._store.supersede(first["id"], second["id"]))
        self.assertIsNotNone(self.memory._store.supersede(second["id"], third["id"]))
        records = self.memory._store.list()
        by_id = {entry["id"]: entry for entry in records}
        self.assertEqual(by_id[first["id"]]["superseded_by"], second["id"])
        self.assertEqual(by_id[second["id"]]["supersedes"], first["id"])
        self.assertEqual(by_id[second["id"]]["superseded_by"], third["id"])
        self.assertEqual(by_id[third["id"]]["supersedes"], second["id"])

    def test_correction_history_rejects_malformed_persisted_metadata(self):
        saved = self.memory._store.add("canonical memory text")
        original = self.memory._store.export_all()[0]
        invalid_revisions = (
            {"text": "old text", "category": "note", "recorded_at": "2026-01-01T00:00:00+00:00", "confidence": True},
            {"text": "old text", "category": "note", "recorded_at": "2026-01-01T00:00:00", "confidence": 0.5},
            {"text": "old text", "category": ["note"], "recorded_at": "2026-01-01T00:00:00+00:00"},
            {"text": "old text", "category": "note", "recorded_at": "2026-01-01T00:00:00+00:00", "provenance": ["owner_confirmed"]},
            {"text": " old text ", "category": "note", "recorded_at": "2026-01-01T00:00:00+00:00"},
        )
        for revision in invalid_revisions:
            with self.subTest(revision=revision):
                corrupted = dict(original, correction_history=[revision])
                self.memory._store._save([corrupted])
                with self.assertRaises(RuntimeError):
                    self.memory._store.list()
        self.memory._store._save([original])
        corrected = self.memory._store.update(saved["id"], "new canonical text")
        self.assertEqual(corrected["correction_history"][0]["text"], "canonical memory text")
        self.assertEqual(self.memory._store.get(saved["id"])["text"], "new canonical text")


    def test_persisted_memory_lifecycle_timestamps_are_timezone_aware_and_ordered(self):
        saved = self.memory._store.add("lifecycle validation")
        original = self.memory._store.export_all()[0]
        invalid_records = (
            dict(original, created_at="2026-01-01T00:00:00"),
            dict(original, created_at="not-a-timestamp"),
            dict(original, created_at="2026-01-02T00:00:00+00:00",
                 updated_at="2026-01-01T00:00:00+00:00"),
            dict(original, created_at="2026-01-01T00:00:00+00:00",
                 updated_at="2026-01-02T00:00:00"),
        )
        for corrupted in invalid_records:
            with self.subTest(record=corrupted):
                self.memory._store._save([corrupted])
                with self.assertRaisesRegex(RuntimeError, "lifecycle"):
                    self.memory._store.list()
        self.memory._store._save([original])
        self.assertEqual(self.memory._store.get(saved["id"])["text"], "lifecycle validation")

    def test_persisted_correction_history_must_fit_record_lifecycle_and_order(self):
        saved = self.memory._store.add("original lifecycle text")
        base = self.memory._store.export_all()[0]
        base["created_at"] = "2026-01-02T00:00:00+00:00"
        base["updated_at"] = "2026-01-04T00:00:00+00:00"
        revision = {
            "text": "previous text", "category": "note",
            "recorded_at": "2026-01-03T00:00:00+00:00",
            "provenance": "owner_explicit", "confidence": 0.8,
        }
        invalid_histories = (
            [dict(revision, recorded_at="2026-01-01T23:59:59+00:00")],
            [dict(revision, recorded_at="2026-01-04T00:00:01+00:00")],
            [
                dict(revision, recorded_at="2026-01-03T00:00:02+00:00"),
                dict(revision, recorded_at="2026-01-03T00:00:01+00:00"),
            ],
        )
        for history in invalid_histories:
            with self.subTest(history=history):
                self.memory._store._save([dict(base, correction_history=history)])
                with self.assertRaisesRegex(RuntimeError, "correction history outside its lifecycle"):
                    self.memory._store.list()

        valid = dict(base, correction_history=[
            dict(revision, recorded_at="2026-01-03T00:00:00+00:00"),
            dict(revision, recorded_at="2026-01-04T00:00:00+00:00"),
        ])
        self.memory._store._save([valid])
        self.assertEqual(len(self.memory._store.list()[0]["correction_history"]), 2)

    def test_store_generated_correction_history_remains_valid(self):
        saved = self.memory._store.add("before correction")
        corrected = self.memory._store.update(saved["id"], "after correction")
        self.assertEqual(len(self.memory._store.list()[0]["correction_history"]), 1)


    def test_authenticated_create_persists_explicit_structured_claim(self):
        status, _ = self.request("POST", "/v1/memory/consent", body={"enabled": True, "context_enabled": True})
        self.assertEqual(status, 200)
        status, result = self.request("POST", "/v1/memory", body={
            "text": "Deployment region is east",
            "category": "note",
            "claim_key": "deployment.region",
            "claim_value": "east",
        })
        self.assertEqual(status, 201)
        self.assertEqual(result["memory"]["claim_key"], "deployment.region")
        self.assertEqual(result["memory"]["claim_value"], "east")
        events = self.audit.list_events(limit=20)
        serialized = json.dumps([event["payload"] for event in events])
        self.assertNotIn("Deployment region is east", serialized)
        self.assertNotIn('"claim_value":"east"', serialized)

    def test_authenticated_create_rejects_partial_claim_pair(self):
        self.memory.enable()
        status, result = self.request("POST", "/v1/memory", body={
            "text": "Deployment region is east",
            "claim_key": "deployment.region",
        })
        self.assertEqual(status, 400)
        self.assertEqual(result["error"], "incomplete_structured_claim")


if __name__ == "__main__":
    unittest.main()
