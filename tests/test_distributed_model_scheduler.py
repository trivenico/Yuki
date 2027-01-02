"""Regression tests for deterministic device placement decisions."""
import unittest

from core.distributed_model_scheduler import (
    DistributedModelScheduler,
    ModelRequirements,
)


def device(device_id, *, online=True, status="idle", cpu=8, ram=16_000, gpu=0):
    capabilities = {
        "cpu_cores": cpu,
        "cpu_millicores": cpu * 1000,
        "ram_available_bytes": ram,
    }
    if gpu:
        capabilities["gpus"] = [{"memory_available_bytes": gpu}]
    return {
        "device_id": device_id,
        "online": online,
        "status": status,
        "capabilities": capabilities,
    }


class DistributedModelSchedulerTests(unittest.TestCase):
    def setUp(self):
        self.scheduler = DistributedModelScheduler()

    def test_best_fit_selects_smallest_sufficient_device(self):
        requirements = ModelRequirements("org/model", memory_bytes=4000)
        result = self.scheduler.plan(requirements, [
            device("large", ram=32_000),
            device("small", ram=5_000),
        ])
        self.assertEqual(result.device_id, "small")
        self.assertEqual(result.status, "planned")
        self.assertEqual(result.eligible_device_ids, ("small", "large"))

    def test_offline_busy_and_insufficient_nodes_are_rejected(self):
        result = self.scheduler.plan(ModelRequirements("org/model", 1000), [
            device("offline", online=False),
            device("busy", status="busy"),
            device("low-ram", ram=500),
        ])
        self.assertIsNone(result.device_id)
        self.assertEqual(result.status, "unscheduled")
        self.assertEqual(
            {item["reason"] for item in result.rejected},
            {"offline", "device_not_idle", "insufficient_or_unknown_ram"},
        )

    def test_gpu_requirements_are_explicit(self):
        requirements = ModelRequirements(
            "org/model", memory_bytes=1000, gpu_memory_bytes=4000, require_gpu=True
        )
        result = self.scheduler.plan(requirements, [
            device("cpu-only", ram=5000),
            device("gpu-low", ram=5000, gpu=2000),
            device("gpu-fit", ram=5000, gpu=8000),
        ])
        self.assertEqual(result.device_id, "gpu-fit")
        self.assertEqual(result.rejected[0]["reason"], "gpu_required")

    def test_allowlist_is_enforced(self):
        result = self.scheduler.plan(
            ModelRequirements("org/model", 1000),
            [device("a"), device("b")],
            allowed_device_ids=["b"],
        )
        self.assertEqual(result.device_id, "b")
        self.assertEqual(result.rejected[0]["reason"], "not_in_allowlist")

    def test_legacy_cpu_cores_without_effective_millicores_fail_closed(self):
        legacy = {
            "device_id": "legacy",
            "online": True,
            "status": "idle",
            "capabilities": {
                "cpu_cores": 8,
                "ram_available_bytes": 16_000,
            },
        }
        result = self.scheduler.plan(
            ModelRequirements("org/model", memory_bytes=1000),
            [legacy],
        )
        self.assertIsNone(result.device_id)
        self.assertEqual(
            result.rejected[0]["reason"],
            "insufficient_or_unknown_cpu",
        )

    def test_unknown_resources_fail_closed(self):
        result = self.scheduler.plan(
            ModelRequirements("org/model", 1000),
            [{
                "device_id": "unknown",
                "online": True,
                "status": "idle",
                "capabilities": {},
            }],
        )
        self.assertIsNone(result.device_id)
        self.assertEqual(
            result.rejected[0]["reason"], "insufficient_or_unknown_cpu"
        )

    def test_unhashable_device_status_is_rejected_as_invalid_input(self):
        for status in ([], {}, {"state": "idle"}):
            with self.subTest(status=status):
                record = device("malformed-status")
                record["status"] = status
                with self.assertRaisesRegex(ValueError, "invalid_device_status"):
                    self.scheduler.plan(
                        ModelRequirements("org/model", 1000),
                        [record],
                    )

    def test_duplicate_and_malformed_devices_are_rejected(self):
        requirements = ModelRequirements("org/model", 1000)
        with self.assertRaisesRegex(ValueError, "duplicate_device_id"):
            self.scheduler.plan(requirements, [device("a"), device("a")])
        with self.assertRaisesRegex(ValueError, "invalid_device_id"):
            self.scheduler.plan(requirements, [device("../bad")])

    def test_device_and_input_limits(self):
        with self.assertRaisesRegex(ValueError, "device_limit_exceeded"):
            DistributedModelScheduler(max_devices=1).plan(
                ModelRequirements("org/model", 1000),
                [device("a"), device("b")],
            )
        with self.assertRaises(ValueError):
            ModelRequirements("org/model", 1000, require_gpu=True)

    def test_fractional_cpu_requirements_use_millicores(self):
        requirements = ModelRequirements(
            "org/model", 1000, cpu_millicores=1500
        )
        sufficient = device("fractional", ram=4000)
        sufficient["capabilities"] = {
            "cpu_millicores": 1750,
            "memory_bytes": 4000,
        }
        self.assertEqual(
            self.scheduler.plan(requirements, [sufficient]).device_id,
            "fractional",
        )
        requirements = ModelRequirements(
            "org/model", 1000, cpu_millicores=1800
        )
        self.assertIsNone(
            self.scheduler.plan(requirements, [sufficient]).device_id
        )

    def test_explicit_subcore_requirement_does_not_need_legacy_whole_core_value(self):
        requirements = ModelRequirements(
            "org/model", memory_bytes=1000, cpu_cores=0, cpu_millicores=250
        )
        record = device("quarter", ram=4000)
        record["capabilities"]["cpu_millicores"] = 250

        result = self.scheduler.plan(requirements, [record])

        self.assertEqual(result.device_id, "quarter")

    def test_legacy_cpu_requirement_still_requires_positive_whole_cores(self):
        with self.assertRaisesRegex(ValueError, "invalid_cpu_cores"):
            ModelRequirements("org/model", memory_bytes=1000, cpu_cores=0)

    def test_subcore_devices_are_rejected_for_one_full_core_workloads(self):
        requirements = ModelRequirements(
            "org/model", memory_bytes=1000, cpu_millicores=1000
        )
        devices = []
        for device_id, capacity in (("quarter", 250), ("half", 500)):
            record = device(device_id, ram=4000)
            record["capabilities"]["cpu_millicores"] = capacity
            devices.append(record)

        result = self.scheduler.plan(requirements, devices)

        self.assertIsNone(result.device_id)
        self.assertEqual(
            {item["device_id"]: item["reason"] for item in result.rejected},
            {
                "quarter": "insufficient_or_unknown_cpu",
                "half": "insufficient_or_unknown_cpu",
            },
        )

    def test_subcore_workloads_fit_only_within_reported_millicores(self):
        records = []
        for device_id, capacity in (("quarter", 250), ("half", 500)):
            record = device(device_id, ram=4000)
            record["capabilities"]["cpu_millicores"] = capacity
            records.append(record)

        quarter = self.scheduler.plan(
            ModelRequirements("org/model", 1000, cpu_millicores=250),
            records,
        )
        half = self.scheduler.plan(
            ModelRequirements("org/model", 1000, cpu_millicores=500),
            records,
        )
        self.assertEqual(quarter.device_id, "quarter")
        self.assertEqual(half.device_id, "half")

    def test_decision_is_plan_only_and_serializable(self):
        result = self.scheduler.plan(
            ModelRequirements("org/model", 1000), [device("a")]
        ).to_dict()
        self.assertEqual(result["status"], "planned")
        self.assertEqual(
            result["reason"], "best_fit_single_device; dispatch_not_performed"
        )
        self.assertNotIn("command", result)
        self.assertNotIn("execution_id", result)

    def test_malformed_fractional_cpu_values_fail_closed(self):
        requirements = ModelRequirements("org/model", 1000, cpu_millicores=250)
        for value in (True, False, -1, 0, 1.5, "250", 4_096_001, None):
            with self.subTest(cpu_millicores=value):
                record = device("malformed")
                record["capabilities"]["cpu_millicores"] = value
                result = self.scheduler.plan(requirements, [record])
                self.assertIsNone(result.device_id)
                self.assertEqual(
                    result.rejected[0]["reason"],
                    "insufficient_or_unknown_cpu",
                )

    def test_fractional_cpu_field_never_falls_back_to_legacy_cores(self):
        requirements = ModelRequirements("org/model", 1000, cpu_millicores=250)
        record = device("legacy-only", cpu=64)
        record["capabilities"].pop("cpu_millicores")
        result = self.scheduler.plan(requirements, [record])
        self.assertIsNone(result.device_id)
        self.assertEqual(
            result.rejected[0]["reason"],
            "insufficient_or_unknown_cpu",
        )

    def test_boolean_resource_values_are_not_accepted_as_integers(self):
        record = device("bool-resource")
        record["capabilities"]["cpu_millicores"] = True
        result = self.scheduler.plan(ModelRequirements("org/model", 1000), [record])
        self.assertIsNone(result.device_id)

    def test_device_generator_is_bounded_before_full_materialization(self):
        consumed = []

        def records():
            while True:
                consumed.append(len(consumed))
                yield device("node-" + str(len(consumed)))

        with self.assertRaisesRegex(ValueError, "device_limit_exceeded"):
            DistributedModelScheduler(max_devices=2).plan(
                ModelRequirements("org/model", 1000), records()
            )
        self.assertEqual(len(consumed), 3)

    def test_allowlist_generator_is_bounded(self):
        def allowlist():
            index = 0
            while True:
                yield "node-" + str(index)
                index += 1

        with self.assertRaisesRegex(ValueError, "device_allowlist_limit_exceeded"):
            DistributedModelScheduler(max_devices=2).plan(
                ModelRequirements("org/model", 1000),
                [device("node-0")],
                allowed_device_ids=allowlist(),
            )


if __name__ == "__main__":
    unittest.main()
