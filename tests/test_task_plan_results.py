import unittest

from core.task_plan_results import (build_step_result_record, validate_step_result_record,
                                    validate_step_result_projection)


class TaskPlanResultTests(unittest.TestCase):
    def test_execution_result_is_digest_bound_and_marked_untrusted(self):
        record = build_step_result_record(
            task_id="task-1", step_id="research", plan_digest="a" * 64,
            result={"summary": "done"}, origin="handler_execution",
        )
        self.assertEqual(record["provenance"], {
            "origin": "handler_execution", "trust": "untrusted_data",
        })
        self.assertEqual(validate_step_result_record(
            record, task_id="task-1", step_id="research", plan_digest="a" * 64,
        ), record)

    def test_recovered_result_requires_actor_and_reference(self):
        with self.assertRaisesRegex(ValueError, "actor identity"):
            build_step_result_record(
                task_id="task-1", step_id="research", plan_digest="a" * 64,
                result={"summary": "done"}, origin="operator_recovery",
            )
        record = build_step_result_record(
            task_id="task-1", step_id="research", plan_digest="a" * 64,
            result={"summary": "done"}, origin="operator_recovery",
            actor_id="operator-1", resolution_reference="incident-1",
        )
        self.assertEqual(record["provenance"]["actor_id"], "operator-1")


    def test_projection_enforces_common_plan_identity_and_aggregate_budget(self):
        first = build_step_result_record(
            task_id="task-1", step_id="a", plan_digest="a" * 64,
            result={"summary": "one"}, origin="handler_execution",
        )
        second = build_step_result_record(
            task_id="task-1", step_id="b", plan_digest="b" * 64,
            result={"summary": "two"}, origin="handler_execution",
        )
        with self.assertRaisesRegex(ValueError, "mixes plan identities"):
            validate_step_result_projection(
                {"a": first, "b": second}, task_id="task-1", omitted_step_ids=[],
            )
        with self.assertRaisesRegex(ValueError, "aggregate budget"):
            validate_step_result_projection(
                {"a": first}, task_id="task-1", omitted_step_ids=[], max_total_bytes=1,
            )

    def test_digest_identity_and_result_size_are_enforced(self):
        record = build_step_result_record(
            task_id="task-1", step_id="research", plan_digest="a" * 64,
            result={"summary": "done"}, origin="handler_execution",
        )
        changed = dict(record)
        changed["result"] = {"summary": "tampered"}
        with self.assertRaisesRegex(ValueError, "digest mismatch"):
            validate_step_result_record(
                changed, task_id="task-1", step_id="research", plan_digest="a" * 64,
            )
        with self.assertRaisesRegex(ValueError, "identity mismatch"):
            validate_step_result_record(
                record, task_id="task-2", step_id="research", plan_digest="a" * 64,
            )
        with self.assertRaisesRegex(ValueError, "byte budget"):
            build_step_result_record(
                task_id="task-1", step_id="research", plan_digest="a" * 64,
                result={"summary": "x" * 100}, origin="handler_execution", max_bytes=32,
            )


if __name__ == "__main__":
    unittest.main()
