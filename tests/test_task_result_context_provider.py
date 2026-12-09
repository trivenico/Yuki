import unittest

from core.task_result_context_provider import TaskResultContextError, TaskResultContextProvider


class FakeTaskStore:
    def __init__(self, task=None):
        self.task = task
        self.calls = []

    def get_for_owner(self, task_id, *, owner_id, session_id):
        self.calls.append((task_id, owner_id, session_id))
        return self.task


class TaskResultContextProviderTests(unittest.TestCase):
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
            def get_for_owner(self, task_id, *, owner_id, session_id):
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

    def test_succeeded_result_rejects_missing_or_naive_lifecycle_timestamps(self):
        for task in (
            {"status": "succeeded", "result": {"ok": True}},
            {"status": "succeeded", "created_at": "2026-12-01T10:00:00", "updated_at": "2026-12-08T11:30:00+00:00", "result": {"ok": True}},
        ):
            with self.subTest(task=task):
                provider = TaskResultContextProvider(FakeTaskStore(task))
                with self.assertRaises(TaskResultContextError):
                    provider.get_context("task-123", owner_id="owner-a", session_id="conversation-a")

if __name__ == "__main__":
    unittest.main()
