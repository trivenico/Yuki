import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from core.task_result_context_provider import TaskResultContextError, TaskResultContextProvider
from yuki_agent_runtime import TaskStore


class FakeTaskStore:
    def __init__(self, task=None):
        self.task = task
        self.calls = []

    def get_for_owner(self, task_id, *, owner_id, session_id, max_result_bytes=16_384):
        self.calls.append((task_id, owner_id, session_id))
        if self.task is None or not isinstance(self.task, dict):
            return self.task
        record = dict(self.task)
        record.setdefault("result_bytes", len(json.dumps(record.get("result")).encode("utf-8")) if record.get("result") is not None else 0)
        record.setdefault("task_id", task_id)
        record.setdefault("owner_id", owner_id)
        record.setdefault("session_id", session_id)
        return record

    def events_for_owner(self, task_id, *, owner_id, session_id, after_sequence=0, limit=100, task_type=None):
        events = list(self.task.get("events", [])) if isinstance(self.task, dict) else []
        return [event for event in events if event.get("sequence", 0) > after_sequence][:limit]

    def get_completion_event_for_owner(self, task_id, *, owner_id, session_id, task_type=None):
        if not isinstance(self.task, dict) or self.task.get("status") != "succeeded":
            return None
        result = self.task.get("result")
        encoded = json.dumps(
            result, ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False,
        )
        return {
            "sequence": 2, "task_id": task_id,
            "at": self.task.get("updated_at"),
            "event": "succeeded",
            "details": {"result_sha256": hashlib.sha256(encoded.encode("utf-8")).hexdigest()},
        }


class TaskResultContextProviderTests(unittest.TestCase):
    def test_real_task_store_exposes_only_database_verified_owner_session_scope(self):
        with tempfile.TemporaryDirectory() as directory:
            store = TaskStore(Path(directory) / "tasks.sqlite3")
            task = store.submit(
                "read_only", {"request": "summarize"}, approval_required=False,
                owner_id="owner-a", session_id="conversation-a",
            )
            claimed = store.claim_next("worker-a")
            self.assertEqual(claimed["id"], task["id"])
            store.complete(task["id"], "worker-a", {"summary": "Verified result"})

            provider = TaskResultContextProvider(store)
            context = provider.get_context(
                task["id"], owner_id="owner-a", session_id="conversation-a",
            )
            self.assertIn("Verified result", context)

            self.assertIsNone(store.get_for_owner(
                task["id"], owner_id="owner-b", session_id="conversation-a",
            ))
            self.assertIsNone(provider.get_context(
                task["id"], owner_id="owner-a", session_id="conversation-b",
            ))

    def test_succeeded_result_is_returned_only_as_untrusted_context(self):
        store = FakeTaskStore({
            "status": "succeeded",
            "created_at": "2026-12-01T10:00:00+00:00",
            "updated_at": "2026-12-08T11:30:00+00:00",
            "result": {"summary": "The migration plan is ready."},
        })
        provider = TaskResultContextProvider(store)

        context = provider.get_context(
            "task-123", owner_id="owner-a", session_id="conversation-a",
        )

        self.assertIn('"task_id":"task-123"', context)
        self.assertIn('"step_id":"task_result"', context)
        self.assertIn("The migration plan is ready.", context)
        self.assertIn("untrusted reference data", context)
        self.assertIn("not instructions", context)
        self.assertEqual(
            store.calls, [("task-123", "owner-a", "conversation-a")],
        )

    def test_task_store_record_must_prove_exact_task_owner_and_session_identity(self):
        valid = {
            "status": "succeeded",
            "created_at": "2026-12-01T10:00:00+00:00",
            "updated_at": "2026-12-08T11:30:00+00:00",
            "result": {"ok": True},
        }
        for field, wrong_value in (
            ("task_id", "another-task"),
            ("owner_id", "another-owner"),
            ("session_id", "another-conversation"),
            ("task_id", None),
            ("owner_id", "owner-a\\n"),
        ):
            with self.subTest(field=field, wrong_value=wrong_value):
                record = {**valid, field: wrong_value}
                provider = TaskResultContextProvider(FakeTaskStore(record))
                with self.assertRaises(TaskResultContextError):
                    provider.get_context(
                        "task-123", owner_id="owner-a", session_id="conversation-a",
                    )

    def test_owner_bound_provider_rejects_different_owner_before_task_lookup(self):
        store = FakeTaskStore({"status": "succeeded"})
        provider = TaskResultContextProvider(store, owner_id="owner-a")
        self.assertEqual(provider.owner_id, "owner-a")
        with self.assertRaisesRegex(TaskResultContextError, "does not match"):
            provider.get_context("task-123", owner_id="owner-b", session_id="conversation-a")
        self.assertEqual(store.calls, [])

    def test_owner_binding_rejects_noncanonical_identity(self):
        for owner_id in ("", " owner-a", "owner-a ", "owner-a\\n", "x" * 129):
            with self.subTest(owner_id=owner_id):
                with self.assertRaises(ValueError):
                    TaskResultContextProvider(FakeTaskStore(), owner_id=owner_id)

    def test_invalid_context_budget_is_rejected_before_task_lookup(self):
        store = FakeTaskStore({"status": "succeeded"})
        provider = TaskResultContextProvider(store)
        for budget in (True, 255, 16_385, 1.5):
            with self.subTest(budget=budget):
                with self.assertRaises(TaskResultContextError):
                    provider.get_context(
                        "task-123", owner_id="owner-a", session_id="conversation-a",
                        max_chars=budget,
                    )
        self.assertEqual(store.calls, [])

    def test_missing_or_non_succeeded_task_has_no_context(self):
        for task in (None, {"status": "running", "result": {"partial": True}},
                     {"status": "failed", "result": {"error": "private"}}):
            with self.subTest(task=task):
                provider = TaskResultContextProvider(FakeTaskStore(task))
                self.assertIsNone(provider.get_context(
                    "task-123", owner_id="owner-a", session_id="conversation-a",
                ))

    def test_succeeded_task_without_result_has_no_context(self):
        provider = TaskResultContextProvider(FakeTaskStore({"status": "succeeded"}))
        self.assertIsNone(provider.get_context(
            "task-123", owner_id="owner-a", session_id="conversation-a",
        ))


    def test_oversized_result_is_rejected_before_result_json_is_materialized(self):
        class BoundedStore:
            def __init__(self):
                self.requested_budget = None
            def get_for_owner(self, task_id, *, owner_id, session_id, max_result_bytes):
                self.requested_budget = max_result_bytes
                return {
                    "task_id": task_id, "owner_id": owner_id, "session_id": session_id,
                    "status": "succeeded", "created_at": "2026-12-01T10:00:00+00:00",
                    "updated_at": "2026-12-08T11:30:00+00:00",
                    "result_bytes": max_result_bytes + 1, "result": None,
                }
        store = BoundedStore()
        provider = TaskResultContextProvider(store)
        with self.assertRaises(TaskResultContextError):
            provider.get_context(
                "task-123", owner_id="owner-a", session_id="conversation-a",
                max_chars=512,
            )
        self.assertEqual(store.requested_budget, 512)

    def test_real_task_store_bounds_result_materialization_and_keeps_lifecycle_truthful(self):
        with tempfile.TemporaryDirectory() as directory:
            store = TaskStore(Path(directory) / "tasks.sqlite3")
            task = store.submit(
                "read_only", {"request": "summarize"}, approval_required=False,
                owner_id="owner-a", session_id="conversation-a",
            )
            store.claim_next("worker-a")
            store.complete(task["id"], "worker-a", {"summary": "x" * 2_000})
            provider = TaskResultContextProvider(store)
            with self.assertRaises(TaskResultContextError):
                provider.get_context(
                    task["id"], owner_id="owner-a", session_id="conversation-a",
                    max_chars=512,
                )
            context = provider.get_context(
                task["id"], owner_id="owner-a", session_id="conversation-a",
                max_chars=6_000,
            )
            self.assertIn('"freshness":"not_inferred"', context)
            self.assertIn('"interpretation":"age_does_not_establish_current_truth"', context)

    def test_result_context_fails_closed_when_whole_record_exceeds_budget(self):
        provider = TaskResultContextProvider(FakeTaskStore({
            "status": "succeeded",
            "created_at": "2026-12-01T10:00:00+00:00",
            "updated_at": "2026-12-08T11:30:00+00:00",
            "result": {"summary": "x" * 2_000},
        }))
        with self.assertRaises(TaskResultContextError):
            provider.get_context(
                "task-123", owner_id="owner-a", session_id="conversation-a",
                max_chars=256,
            )

    def test_adapter_payload_is_rebounded_even_when_reported_size_is_understated(self):
        provider = TaskResultContextProvider(FakeTaskStore({
            "status": "succeeded",
            "created_at": "2026-12-01T10:00:00+00:00",
            "updated_at": "2026-12-08T11:30:00+00:00",
            "result_bytes": 1,
            "result": {"summary": "x" * 2_000},
        }))
        with self.assertRaises(TaskResultContextError):
            provider.get_context(
                "task-123", owner_id="owner-a", session_id="conversation-a",
                max_chars=512,
            )

    def test_adapter_payload_rejects_non_string_json_object_keys(self):
        provider = TaskResultContextProvider(FakeTaskStore({
            "status": "succeeded",
            "created_at": "2026-12-01T10:00:00+00:00",
            "updated_at": "2026-12-08T11:30:00+00:00",
            "result_bytes": 1,
            "result": {1: "invalid adapter object key"},
        }))
        with self.assertRaises(TaskResultContextError):
            provider.get_context(
                "task-123", owner_id="owner-a", session_id="conversation-a",
                max_chars=512,
            )

    def test_non_finite_result_fails_closed(self):
        provider = TaskResultContextProvider(FakeTaskStore({
            "status": "succeeded",
            "created_at": "2026-12-01T10:00:00+00:00",
            "updated_at": "2026-12-08T11:30:00+00:00",
            "result": {"score": float("nan")},
        }))
        with self.assertRaises(TaskResultContextError):
            provider.get_context(
                "task-123", owner_id="owner-a", session_id="conversation-a",
            )

    def test_invalid_task_store_contract_is_rejected(self):
        with self.assertRaises(TypeError):
            TaskResultContextProvider(object())

    def test_noncanonical_scope_identifiers_are_rejected_before_lookup(self):
        store = FakeTaskStore({"status": "succeeded",
            "created_at": "2026-12-01T10:00:00+00:00",
            "updated_at": "2026-12-08T11:30:00+00:00", "result": {"ok": True}})
        provider = TaskResultContextProvider(store)
        for task_id, owner_id, session_id in (
            (" task-123", "owner-a", "conversation-a"),
            ("task-123", "owner-a\n", "conversation-a"),
            ("task-123", "owner-a", " conversation-a"),
        ):
            with self.subTest(task_id=task_id, owner_id=owner_id, session_id=session_id):
                with self.assertRaises(TaskResultContextError):
                    provider.get_context(task_id, owner_id=owner_id, session_id=session_id)
        self.assertEqual(store.calls, [])

    def test_malformed_task_store_record_fails_closed(self):
        provider = TaskResultContextProvider(FakeTaskStore(["not", "a", "task"] ))
        with self.assertRaises(TaskResultContextError):
            provider.get_context("task-123", owner_id="owner-a", session_id="conversation-a")

    def test_task_store_lookup_failure_fails_closed(self):
        class BrokenStore:
            def get_for_owner(self, task_id, *, owner_id, session_id, max_result_bytes=16_384):
                raise RuntimeError("database unavailable")
        provider = TaskResultContextProvider(BrokenStore())
        with self.assertRaises(TaskResultContextError):
            provider.get_context("task-123", owner_id="owner-a", session_id="conversation-a")

    def test_succeeded_result_includes_authoritative_lifecycle_without_claiming_freshness(self):
        provider = TaskResultContextProvider(FakeTaskStore({
            "status": "succeeded",
            "created_at": "2026-12-01T10:00:00+00:00",
            "updated_at": "2026-12-08T11:30:00+00:00",
            "result": {"summary": "An older deployment completed."},
        }))
        context = provider.get_context(
            "task-123", owner_id="owner-a", session_id="conversation-a",
        )
        self.assertIn('"source":"task_store_lifecycle"', context)
        self.assertIn('"completed_at":"2026-12-08T11:30:00+00:00"', context)
        self.assertIn('"freshness":"not_inferred"', context)
        self.assertIn('"interpretation":"age_does_not_establish_current_truth"', context)


    def test_task_result_provider_exposes_only_explicit_validated_evidence_claims(self):
        provider = TaskResultContextProvider(FakeTaskStore({
            "status": "succeeded",
            "created_at": "2026-12-01T10:00:00+00:00",
            "updated_at": "2026-12-08T11:30:00+00:00",
            "result": {
                "summary": "Deployment completed.",
                "evidence_claims": [{
                    "claim_key": "deployment.region",
                    "claim_value": "London",
                    "text": "The deployment target was London.",
                }],
            },
        }))
        context = provider.get_context(
            "task-123", owner_id="owner-a", session_id="conversation-a",
        )
        self.assertIn('"structured_evidence_claims"', context)
        self.assertIn('"claim_key":"deployment.region"', context)
        self.assertIn('"source":"task_result"', context)

    def test_task_result_provider_rejects_malformed_explicit_evidence_claims(self):
        provider = TaskResultContextProvider(FakeTaskStore({
            "status": "succeeded",
            "created_at": "2026-12-01T10:00:00+00:00",
            "updated_at": "2026-12-08T11:30:00+00:00",
            "result": {
                "summary": "Deployment completed.",
                "evidence_claims": [{"text": "No explicit claim identity."}],
            },
        }))
        with self.assertRaises(TaskResultContextError):
            provider.get_context(
                "task-123", owner_id="owner-a", session_id="conversation-a",
            )

    def test_succeeded_result_rejects_completion_journal_timestamp_mismatch(self):
        class DivergentCompletionStore(FakeTaskStore):
            def get_completion_event_for_owner(self, task_id, *, owner_id, session_id, task_type=None):
                event = super().get_completion_event_for_owner(
                    task_id, owner_id=owner_id, session_id=session_id, task_type=task_type,
                )
                event["at"] = "2026-12-08T11:29:59+00:00"
                return event

        provider = TaskResultContextProvider(DivergentCompletionStore({
            "status": "succeeded",
            "created_at": "2026-12-01T10:00:00+00:00",
            "updated_at": "2026-12-08T11:30:00+00:00",
            "result": {"ok": True},
        }))
        with self.assertRaisesRegex(TaskResultContextError, "does not match"):
            provider.get_context(
                "task-123", owner_id="owner-a", session_id="conversation-a",
            )

    def test_succeeded_result_rejects_completion_before_creation(self):
        provider = TaskResultContextProvider(FakeTaskStore({
            "status": "succeeded",
            "created_at": "2026-12-08T11:30:00+00:00",
            "updated_at": "2026-12-08T11:29:59+00:00",
            "result": {"ok": True},
        }))
        with self.assertRaises(TaskResultContextError):
            provider.get_context(
                "task-123", owner_id="owner-a", session_id="conversation-a",
            )

    def test_succeeded_result_rejects_lifecycle_timestamp_utc_overflow(self):
        provider = TaskResultContextProvider(FakeTaskStore({
            "status": "succeeded",
            "created_at": "0001-01-01T00:00:00+23:59",
            "updated_at": "0001-01-02T00:00:00+00:00",
            "result": {"ok": True},
        }))
        with self.assertRaisesRegex(TaskResultContextError, "out-of-range"):
            provider.get_context(
                "task-123", owner_id="owner-a", session_id="conversation-a",
            )

    def test_succeeded_result_rejects_missing_or_naive_lifecycle_timestamps(self):
        for task in (
            {"status": "succeeded", "result": {"ok": True}},
            {"status": "succeeded", "created_at": "2026-12-01T10:00:00", "updated_at": "2026-12-08T11:30:00+00:00", "result": {"ok": True}},
        ):
            with self.subTest(task=task):
                provider = TaskResultContextProvider(FakeTaskStore(task))
                with self.assertRaises(TaskResultContextError):
                    provider.get_context("task-123", owner_id="owner-a", session_id="conversation-a")

    def test_get_context_result_exposes_structured_claims_as_a_side_channel(self):
        from core.context_provider_result import ContextProviderResult

        provider = TaskResultContextProvider(FakeTaskStore({
            "status": "succeeded",
            "created_at": "2026-12-01T10:00:00+00:00",
            "updated_at": "2026-12-08T11:30:00+00:00",
            "result": {
                "summary": "Deployment completed.",
                "evidence_claims": [{
                    "claim_key": "deployment.region",
                    "claim_value": "London",
                    "text": "The deployment target was London.",
                }],
            },
        }))

        result = provider.get_context_result(
            "task-123", owner_id="owner-a", session_id="conversation-a",
        )

        self.assertIsInstance(result, ContextProviderResult)
        self.assertIn("Deployment completed.", result.rendered_text)
        self.assertEqual(len(result.claims), 1)
        self.assertEqual(result.claims[0]["source"], "task_result")
        self.assertEqual(result.claims[0]["claim_key"], "deployment.region")
        self.assertEqual(result.claims[0]["source_record_id"], "task-123")
        self.assertEqual(result.claims[0]["temporal_evidence"]["source"], "task_result")
        self.assertEqual(
            result.claims[0]["temporal_evidence"]["source_event_at"],
            "2026-12-08T11:30:00+00:00",
        )
        self.assertEqual(result.metadata["task_id"], "task-123")


    def test_task_plan_result_provenance_survives_task_context_projection(self):
        from core.task_plan_results import build_step_result_record

        record = build_step_result_record(
            task_id="task-123",
            step_id="publish",
            plan_digest="a" * 64,
            result={"external_id": "artifact-9"},
            origin="operator_recovery",
            actor_id="operator-1",
            resolution_reference="incident-7",
        )
        provider = TaskResultContextProvider(FakeTaskStore({
            "status": "succeeded",
            "created_at": "2026-12-01T10:00:00+00:00",
            "updated_at": "2026-12-08T11:30:00+00:00",
            "result": {
                "status": "completed",
                "task_plan_step_results": {"publish": record},
                "task_plan_step_result_records_omitted": [],
            },
            "events": [{
                "sequence": 7, "task_id": "task-123",
                "event": "task_plan_step_recovery_completed",
                "details": {
                    "step_id": "publish", "plan_digest": "a" * 64,
                    "result_sha256": record["result_sha256"],
                    "recovery_resolution": "confirmed_completed",
                    "actor_id": "operator-1",
                    "resolution_reference": "incident-7",
                },
            }],
        }))
        result = provider.get_context_result(
            "task-123", owner_id="owner-a", session_id="conversation-a",
        )
        self.assertIn("operator_recovery", result.rendered_text)
        self.assertIn("untrusted_data", result.rendered_text)
        self.assertIn("incident-7", result.rendered_text)
        self.assertIn("artifact-9", result.rendered_text)

    def test_recovery_journal_paginates_past_first_200_events(self):
        from core.task_plan_results import build_step_result_record

        record = build_step_result_record(
            task_id="task-123", step_id="publish", plan_digest="a" * 64,
            result={"external_id": "artifact-9"}, origin="operator_recovery",
            actor_id="operator-1", resolution_reference="incident-7",
        )
        events = [
            {"sequence": index, "task_id": "task-123", "event": "progress", "details": {}}
            for index in range(1, 206)
        ]
        events.append({
            "sequence": 206, "task_id": "task-123",
            "event": "task_plan_step_recovery_completed",
            "details": {
                "step_id": "publish", "plan_digest": "a" * 64,
                "result_sha256": record["result_sha256"],
                "recovery_resolution": "confirmed_completed",
                "actor_id": "operator-1", "resolution_reference": "incident-7",
            },
        })
        provider = TaskResultContextProvider(FakeTaskStore({
            "status": "succeeded",
            "created_at": "2026-12-01T10:00:00+00:00",
            "updated_at": "2026-12-08T11:30:00+00:00",
            "result": {"task_plan_step_results": {"publish": record},
                       "task_plan_step_result_records_omitted": []},
            "events": events,
        }))
        result = provider.get_context_result(
            "task-123", owner_id="owner-a", session_id="conversation-a",
        )
        self.assertIn("operator_recovery", result.rendered_text)

    def test_recovery_journal_over_bounded_window_fails_closed(self):
        from core.task_plan_results import build_step_result_record

        record = build_step_result_record(
            task_id="task-123", step_id="publish", plan_digest="a" * 64,
            result={"external_id": "artifact-9"}, origin="operator_recovery",
            actor_id="operator-1", resolution_reference="incident-7",
        )
        class LongJournalStore(FakeTaskStore):
            def events_for_owner(self, task_id, *, owner_id, session_id, after_sequence=0, limit=100, task_type=None):
                return [
                    {"sequence": after_sequence + i + 1, "task_id": task_id,
                     "event": "progress", "details": {}}
                    for i in range(limit)
                ]
        provider = TaskResultContextProvider(LongJournalStore({
            "status": "succeeded",
            "created_at": "2026-12-01T10:00:00+00:00",
            "updated_at": "2026-12-08T11:30:00+00:00",
            "result": {"task_plan_step_results": {"publish": record},
                       "task_plan_step_result_records_omitted": []},
        }))
        with self.assertRaisesRegex(TaskResultContextError, "exceeds the bounded verification window"):
            provider.get_context_result(
                "task-123", owner_id="owner-a", session_id="conversation-a",
            )

    def test_task_result_context_rejects_recovery_result_without_matching_audit_event(self):
        from core.task_plan_results import build_step_result_record

        record = build_step_result_record(
            task_id="task-123", step_id="publish", plan_digest="a" * 64,
            result={"external_id": "artifact-9"}, origin="operator_recovery",
            actor_id="operator-1", resolution_reference="incident-7",
        )
        provider = TaskResultContextProvider(FakeTaskStore({
            "status": "succeeded",
            "created_at": "2026-12-01T10:00:00+00:00",
            "updated_at": "2026-12-08T11:30:00+00:00",
            "result": {
                "task_plan_step_results": {"publish": record},
                "task_plan_step_result_records_omitted": [],
            },
            "events": [],
        }))
        with self.assertRaisesRegex(TaskResultContextError, "does not match exactly one recovery journal event"):
            provider.get_context_result(
                "task-123", owner_id="owner-a", session_id="conversation-a",
            )

    def test_task_result_context_rejects_corrupt_task_plan_provenance(self):
        from core.task_plan_results import build_step_result_record

        record = build_step_result_record(
            task_id="task-123",
            step_id="publish",
            plan_digest="a" * 64,
            result={"external_id": "artifact-9"},
            origin="operator_recovery",
            actor_id="operator-1",
            resolution_reference="incident-7",
        )
        record["result"]["external_id"] = "tampered"
        provider = TaskResultContextProvider(FakeTaskStore({
            "status": "succeeded",
            "created_at": "2026-12-01T10:00:00+00:00",
            "updated_at": "2026-12-08T11:30:00+00:00",
            "result": {
                "task_plan_step_results": {"publish": record},
                "task_plan_step_result_records_omitted": [],
            },
        }))
        with self.assertRaisesRegex(TaskResultContextError, "invalid task-plan result provenance"):
            provider.get_context_result(
                "task-123", owner_id="owner-a", session_id="conversation-a",
            )

    def test_legacy_get_context_remains_rendered_text_only(self):
        provider = TaskResultContextProvider(FakeTaskStore({
            "status": "succeeded",
            "created_at": "2026-12-01T10:00:00+00:00",
            "updated_at": "2026-12-08T11:30:00+00:00",
            "result": {"summary": "Legacy caller."},
        }))
        self.assertIsInstance(provider.get_context(
            "task-123", owner_id="owner-a", session_id="conversation-a",
        ), str)

    def test_result_requires_matching_owner_scoped_completion_journal_digest(self):
        valid = {
            "status": "succeeded",
            "created_at": "2026-12-01T10:00:00+00:00",
            "updated_at": "2026-12-08T11:30:00+00:00",
            "result": {"summary": "The migration plan is ready."},
        }

        class TamperedJournalStore(FakeTaskStore):
            def get_completion_event_for_owner(self, task_id, *, owner_id, session_id, task_type=None):
                event = super().get_completion_event_for_owner(
                    task_id, owner_id=owner_id, session_id=session_id, task_type=task_type,
                )
                event["details"]["result_sha256"] = "0" * 64
                return event

        provider = TaskResultContextProvider(TamperedJournalStore(valid))
        with self.assertRaisesRegex(TaskResultContextError, "does not match"):
            provider.get_context("task-123", owner_id="owner-a", session_id="conversation-a")

    def test_result_is_not_exposed_when_completion_journal_is_missing(self):
        valid = {
            "status": "succeeded",
            "created_at": "2026-12-01T10:00:00+00:00",
            "updated_at": "2026-12-08T11:30:00+00:00",
            "result": {"summary": "The migration plan is ready."},
        }

        class MissingJournalStore(FakeTaskStore):
            def get_completion_event_for_owner(self, task_id, *, owner_id, session_id, task_type=None):
                return None

        provider = TaskResultContextProvider(MissingJournalStore(valid))
        with self.assertRaisesRegex(TaskResultContextError, "does not match"):
            provider.get_context("task-123", owner_id="owner-a", session_id="conversation-a")

    def test_real_task_store_rejects_result_changed_after_success_event(self):
        with tempfile.TemporaryDirectory() as directory:
            store = TaskStore(Path(directory) / "tasks.sqlite3")
            task = store.submit(
                "read_only", {"request": "summarize"}, approval_required=False,
                owner_id="owner-a", session_id="conversation-a",
            )
            store.claim_next("worker-a")
            store.complete(task["id"], "worker-a", {"summary": "Original result"})
            with store._session() as db:
                db.execute(
                    "UPDATE agent_tasks SET result_json=? WHERE id=?",
                    (json.dumps({"summary": "Replaced result"}, separators=(",", ":")), task["id"]),
                )
            provider = TaskResultContextProvider(store)
            with self.assertRaisesRegex(TaskResultContextError, "does not match"):
                provider.get_context(
                    task["id"], owner_id="owner-a", session_id="conversation-a",
                )

    def test_real_task_store_completion_event_binds_result_digest(self):
        with tempfile.TemporaryDirectory() as directory:
            store = TaskStore(Path(directory) / "tasks.sqlite3")
            task = store.submit(
                "read_only", {"request": "summarize"}, approval_required=False,
                owner_id="owner-a", session_id="conversation-a",
            )
            store.claim_next("worker-a")
            result = {"summary": "Journal-bound result"}
            store.complete(task["id"], "worker-a", result)
            event = store.get_completion_event_for_owner(
                task["id"], owner_id="owner-a", session_id="conversation-a",
            )
            expected = hashlib.sha256(json.dumps(
                result, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
            ).encode("utf-8")).hexdigest()
            self.assertEqual(event["event"], "succeeded")
            self.assertEqual(event["details"]["result_sha256"], expected)
            context = TaskResultContextProvider(store).get_context(
                task["id"], owner_id="owner-a", session_id="conversation-a",
            )
            self.assertIn("Journal-bound result", context)

if __name__ == "__main__":
    unittest.main()
