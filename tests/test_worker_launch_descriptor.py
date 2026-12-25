import json
import unittest

from automation.worker_launch_descriptor import (
    WorkerLaunchDescriptor,
    WorkerLaunchDescriptorError,
)


class WorkerLaunchDescriptorTests(unittest.TestCase):
    def descriptor(self, **overrides):
        values = {
            "worker_id": "research-worker",
            "instance_id": "child-instance-01",
            "runtime_profile_id": "trusted-research-runtime",
            "resource_profile_id": "bounded-cpu-profile",
            "specialist_ids": ("research", "summarizer"),
            "manifest_digests": (
                ("research", "a" * 64),
                ("summarizer", "b" * 64),
            ),
        }
        values.update(overrides)
        return WorkerLaunchDescriptor(**values)

    def test_round_trip_is_canonical_and_digest_is_stable(self):
        descriptor = self.descriptor()
        encoded = descriptor.to_bytes()
        restored = WorkerLaunchDescriptor.from_bytes(encoded)

        self.assertEqual(restored, descriptor)
        self.assertEqual(restored.to_bytes(), encoded)
        self.assertEqual(restored.digest(), descriptor.digest())

    def test_unknown_fields_are_rejected(self):
        payload = json.loads(self.descriptor().to_bytes())
        payload["python_module"] = "untrusted.module"
        with self.assertRaisesRegex(WorkerLaunchDescriptorError, "descriptor_fields_invalid"):
            WorkerLaunchDescriptor.from_bytes(json.dumps(payload).encode())

    def test_duplicate_json_keys_are_rejected(self):
        encoded = (
            b'{"protocol_version":1,"protocol_version":1,'
            b'"worker_id":"research-worker"}'
        )
        with self.assertRaisesRegex(WorkerLaunchDescriptorError, "duplicate_json_key"):
            WorkerLaunchDescriptor.from_bytes(encoded)

    def test_manifest_pins_must_match_specialist_set(self):
        with self.assertRaisesRegex(WorkerLaunchDescriptorError, "manifest_pins_mismatch"):
            self.descriptor(manifest_digests=(("research", "a" * 64),))

    def test_duplicate_specialist_ids_are_rejected(self):
        with self.assertRaisesRegex(WorkerLaunchDescriptorError, "specialist_ids_duplicate"):
            self.descriptor(specialist_ids=("research", "research"))

    def test_invalid_manifest_digest_is_rejected(self):
        with self.assertRaisesRegex(WorkerLaunchDescriptorError, "manifest_digest_invalid"):
            self.descriptor(manifest_digests=(
                ("research", "not-a-digest"),
                ("summarizer", "b" * 64),
            ))

    def test_boolean_protocol_version_is_not_accepted_as_integer(self):
        with self.assertRaisesRegex(WorkerLaunchDescriptorError, "protocol_version_unsupported"):
            self.descriptor(protocol_version=True)

    def test_boolean_timeout_is_not_accepted_as_integer(self):
        with self.assertRaisesRegex(WorkerLaunchDescriptorError, "startup_timeout_ms_out_of_range"):
            self.descriptor(startup_timeout_ms=True)

    def test_timeout_must_be_bounded(self):
        with self.assertRaisesRegex(WorkerLaunchDescriptorError, "startup_timeout_ms_out_of_range"):
            self.descriptor(startup_timeout_ms=300_001)

    def test_oversized_and_empty_descriptors_are_rejected(self):
        for encoded in (b"", b" " * 16_385):
            with self.subTest(size=len(encoded)):
                with self.assertRaises(WorkerLaunchDescriptorError):
                    WorkerLaunchDescriptor.from_bytes(encoded)

    def test_non_finite_json_values_are_rejected(self):
        encoded = (
            b'{"protocol_version":NaN,"worker_id":"research-worker",'
            b'"instance_id":"child-instance-01","runtime_profile_id":"trusted-runtime",'
            b'"resource_profile_id":"bounded-profile","specialist_ids":["research"],'
            b'"manifest_digests":{"research":"' + b"a" * 64 + b'"},'
            b'"startup_timeout_ms":15000}'
        )
        with self.assertRaisesRegex(WorkerLaunchDescriptorError, "non_finite_json_number"):
            WorkerLaunchDescriptor.from_bytes(encoded)


    def test_rejects_integer_tokens_exceeding_python_json_conversion_limit(self):
        encoded = (
            b'{"protocol_version":' + b"9" * 5000 +
            b',"worker_id":"research-worker",'
            b'"instance_id":"child-instance-01",'
            b'"runtime_profile_id":"trusted-runtime",'
            b'"resource_profile_id":"bounded-profile",'
            b'"specialist_ids":["research"],'
            b'"manifest_digests":{"research":"' + b"a" * 64 + b'"},'
            b'"startup_timeout_ms":15000}'
        )
        with self.assertRaisesRegex(WorkerLaunchDescriptorError, "descriptor_json_invalid"):
            WorkerLaunchDescriptor.from_bytes(encoded)


    def test_rejects_pathologically_nested_json_without_leaking_recursion_error(self):
        encoded = b"[" * 2000 + b"0" + b"]" * 2000
        with self.assertRaisesRegex(WorkerLaunchDescriptorError, "descriptor_json_invalid"):
            WorkerLaunchDescriptor.from_bytes(encoded)

    def test_outbound_descriptor_enforces_wire_size_limit(self):
        specialist_ids = tuple(f"specialist-{index:02d}-" + "x" * 110 for index in range(64))
        manifest_digests = tuple(
            (specialist_id, f"{index:064x}")
            for index, specialist_id in enumerate(specialist_ids)
        )
        descriptor = self.descriptor(
            specialist_ids=specialist_ids,
            manifest_digests=manifest_digests,
        )
        with self.assertRaisesRegex(WorkerLaunchDescriptorError, "descriptor_too_large"):
            descriptor.to_bytes()

    def test_descriptor_does_not_accept_non_bytes_input(self):
        with self.assertRaisesRegex(WorkerLaunchDescriptorError, "descriptor_type_invalid"):
            WorkerLaunchDescriptor.from_bytes("{}")


if __name__ == "__main__":
    unittest.main()
