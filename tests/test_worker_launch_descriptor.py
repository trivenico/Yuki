import json
import unittest

from automation.worker_launch_descriptor import (
    SpecialistManifestPin,
    WorkerLaunchDescriptor,
    WorkerLaunchDescriptorError,
)


class WorkerLaunchDescriptorTests(unittest.TestCase):
    def setUp(self):
        self.descriptor = WorkerLaunchDescriptor(
            deployment_id="deploy-01",
            worker_id="research-worker",
            runtime_profile="local-research",
            resource_policy="bounded-default",
            startup_timeout_ms=15_000,
            specialists=(SpecialistManifestPin("research", "1.2.3", "a" * 64),),
        )

    def test_round_trip_is_canonical(self):
        encoded = self.descriptor.to_json()
        decoded = WorkerLaunchDescriptor.from_json(encoded)
        self.assertEqual(decoded, self.descriptor)
        self.assertEqual(decoded.to_json(), encoded)

    def test_rejects_unknown_fields(self):
        value = self.descriptor.to_dict()
        value["database_path"] = "/private/path"
        with self.assertRaisesRegex(WorkerLaunchDescriptorError, "descriptor_fields_invalid"):
            WorkerLaunchDescriptor.from_json(json.dumps(value))

    def test_rejects_duplicate_json_keys(self):
        raw = self.descriptor.to_json()
        duplicate = raw[:-1] + ',"worker_id":"other"}'
        with self.assertRaisesRegex(WorkerLaunchDescriptorError, "descriptor_duplicate_key"):
            WorkerLaunchDescriptor.from_json(duplicate)

    def test_rejects_duplicate_specialist_ids(self):
        with self.assertRaisesRegex(WorkerLaunchDescriptorError, "specialist_agent_id_duplicate"):
            WorkerLaunchDescriptor(
                deployment_id="deploy-01", worker_id="worker",
                runtime_profile="local", resource_policy="default",
                startup_timeout_ms=15_000,
                specialists=(
                    SpecialistManifestPin("research", "1.0.0", "a" * 64),
                    SpecialistManifestPin("research", "1.0.1", "b" * 64),
                ),
            )

    def test_rejects_invalid_digest_and_boolean_timeout(self):
        with self.assertRaisesRegex(WorkerLaunchDescriptorError, "specialist_digest_invalid"):
            WorkerLaunchDescriptor(
                deployment_id="deploy-01", worker_id="worker",
                runtime_profile="local", resource_policy="default",
                startup_timeout_ms=15_000,
                specialists=(SpecialistManifestPin("research", "1.0.0", "z" * 64),),
            )
        with self.assertRaisesRegex(WorkerLaunchDescriptorError, "startup_timeout_ms_out_of_range"):
            WorkerLaunchDescriptor(
                deployment_id="deploy-01", worker_id="worker",
                runtime_profile="local", resource_policy="default",
                startup_timeout_ms=True,
                specialists=(SpecialistManifestPin("research", "1.0.0", "a" * 64),),
            )

    def test_rejects_oversized_and_invalid_utf8_payloads(self):
        with self.assertRaisesRegex(WorkerLaunchDescriptorError, "descriptor_too_large"):
            WorkerLaunchDescriptor.from_json(" " * 16_385)
        with self.assertRaisesRegex(WorkerLaunchDescriptorError, "descriptor_too_large"):
            WorkerLaunchDescriptor.from_json(bytearray(16_385))
        with self.assertRaisesRegex(WorkerLaunchDescriptorError, "descriptor_too_large"):
            WorkerLaunchDescriptor.from_json(b" " * 16_385)
        with self.assertRaisesRegex(WorkerLaunchDescriptorError, "descriptor_encoding_invalid"):
            WorkerLaunchDescriptor.from_json(b"\xff\xfe")
        unpaired_surrogate = '{"field":"' + chr(0xD800) + '"}'
        with self.assertRaisesRegex(WorkerLaunchDescriptorError, "descriptor_encoding_invalid"):
            WorkerLaunchDescriptor.from_json(unpaired_surrogate)

    def test_rejects_excessively_nested_json_without_leaking_recursion_error(self):
        payload = "[" * 2_000 + "0" + "]" * 2_000
        with self.assertRaisesRegex(WorkerLaunchDescriptorError, "descriptor_json_invalid"):
            WorkerLaunchDescriptor.from_json(payload)

    def test_rejects_unsupported_protocol_version(self):
        value = self.descriptor.to_dict()
        value["protocol_version"] = 2
        with self.assertRaisesRegex(WorkerLaunchDescriptorError, "protocol_version_unsupported"):
            WorkerLaunchDescriptor.from_json(json.dumps(value))


    def test_rejects_duplicate_nested_manifest_pin_keys(self):
        raw = self.descriptor.to_json().replace(
            '"agent_id":"research"',
            '"agent_id":"research","agent_id":"attacker"',
        )
        with self.assertRaisesRegex(
            WorkerLaunchDescriptorError, "descriptor_duplicate_key"
        ):
            WorkerLaunchDescriptor.from_json(raw)

    def test_rejects_non_standard_json_numeric_constants(self):
        raw = self.descriptor.to_json().replace(
            '"startup_timeout_ms":15000',
            '"startup_timeout_ms":NaN',
        )
        with self.assertRaisesRegex(
            WorkerLaunchDescriptorError, "descriptor_constant_invalid"
        ):
            WorkerLaunchDescriptor.from_json(raw)



if __name__ == "__main__":
    unittest.main()
