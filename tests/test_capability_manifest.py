import unittest
from dataclasses import replace
from pathlib import Path
import tempfile

from core.capability_manifest import (
    CAPABILITY_STATUSES,
    DEFAULT_CAPABILITIES,
    CapabilityContract,
    manifest_as_dicts,
    validate_manifest,
)


class CapabilityManifestTests(unittest.TestCase):
    def test_default_manifest_is_valid_and_evidence_exists(self):
        self.assertEqual(validate_manifest(repository_root=Path(__file__).resolve().parents[1]), [])

    def test_capability_ids_are_unique_and_statuses_are_valid(self):
        ids = [item.capability_id for item in DEFAULT_CAPABILITIES]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertTrue(all(item.status in CAPABILITY_STATUSES for item in DEFAULT_CAPABILITIES))

    def test_specialist_capabilities_match_verified_entrypoints_and_limits(self):
        from core.capability_manifest import capability_manifest

        contracts = {item.capability_id: item for item in capability_manifest()}
        self.assertEqual(contracts["specialist-orchestration"].status, "experimental")
        self.assertEqual(contracts["specialist-worker"].status, "experimental")
        self.assertEqual(contracts["specialist-read-tools"].status, "experimental")
        self.assertIn("automation/agent_coordinator.py",
                      contracts["specialist-orchestration"].entrypoints)
        self.assertIn("tests/test_specialist_worker.py",
                      contracts["specialist-worker"].test_evidence)
        self.assertTrue(any("No write" in item for item in
                            contracts["specialist-read-tools"].limitations))

    def test_skill_dependency_planning_is_registered_as_experimental(self):
        from core.capability_manifest import capability_manifest

        contracts = {item.capability_id: item for item in capability_manifest()}
        contract = contracts["skill-dependency-planning"]
        self.assertEqual(contract.status, "experimental")
        self.assertIn("core/skill_packs.py", contract.entrypoints)
        self.assertIn("yuki_cli.py", contract.entrypoints)
        self.assertTrue(any("not full PEP 440" in item for item in contract.limitations))
        self.assertTrue(any("does not grant permission" in item for item in contract.limitations))

    def test_implemented_capability_requires_test_evidence(self):
        contract = CapabilityContract(
            capability_id="test-capability", name="Example", status="implemented",
            summary="An implemented contract", entrypoints=("example.py",),
            dependencies=(), permissions=(), side_effects=(), deployments=("local",),
            risk="low", test_evidence=(),
        )
        self.assertTrue(any("require test evidence" in error for error in contract.validate()))

    def test_invalid_status_risk_and_deployment_are_rejected(self):
        contract = replace(
            DEFAULT_CAPABILITIES[0], status="magic", risk="infinite",
            deployments=("internet",),
        )
        errors = contract.validate()
        self.assertTrue(any("unsupported status" in error for error in errors))
        self.assertTrue(any("unsupported risk" in error for error in errors))
        self.assertTrue(any("deployments" in error for error in errors))

    def test_missing_evidence_file_fails_validation(self):
        contract = replace(DEFAULT_CAPABILITIES[0], test_evidence=("tests/not_a_real_test.py",))
        self.assertTrue(any("does not exist" in error for error in validate_manifest(
            [contract], repository_root=Path(__file__).resolve().parents[1]
        )))

    def test_evidence_symlink_cannot_escape_repository_root(self):
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as outside:
            root_path = Path(root)
            evidence_dir = root_path / "tests"
            evidence_dir.mkdir()
            outside_file = Path(outside) / "external_test.py"
            outside_file.write_text("pass\n", encoding="utf-8")
            link = evidence_dir / "escaped.py"
            try:
                link.symlink_to(outside_file)
            except (OSError, NotImplementedError):
                self.skipTest("symlinks are unavailable on this platform")
            contract = replace(
                DEFAULT_CAPABILITIES[0],
                test_evidence=("tests/escaped.py",),
            )
            errors = validate_manifest([contract], repository_root=root_path)
            self.assertTrue(any("unsafe test evidence path" in error for error in errors))

    def test_manifest_validator_rejects_non_contract_entries(self):
        errors = validate_manifest([object()])
        self.assertTrue(any("manifest entries must be CapabilityContract values" in error for error in errors))

    def test_malformed_contract_fields_return_validation_errors(self):
        malformed = replace(
            DEFAULT_CAPABILITIES[0],
            capability_id=[],
            status=[],
            risk={},
            name=None,
            entrypoints=["not-a-tuple"],
            deployments=("local", "remote"),
        )
        errors = malformed.validate()
        self.assertTrue(any("capability_id" in error for error in errors))
        self.assertTrue(any("unsupported status" in error for error in errors))
        self.assertTrue(any("unsupported risk" in error for error in errors))
        self.assertTrue(any("entrypoints" in error for error in errors))
        self.assertTrue(any("deployments" in error for error in errors))


    def test_manifest_export_is_json_safe(self):
        from json import dumps, loads
        result = loads(dumps(manifest_as_dicts()))
        self.assertEqual(result[0]["capability_id"], "skill-registry")
        self.assertIsInstance(result[0]["entrypoints"], list)


    def test_reservation_fenced_inference_contract_preserves_admission_blocker(self):
        from core.capability_manifest import capability_manifest

        contracts = {item.capability_id: item for item in capability_manifest()}
        contract = contracts["reservation-fenced-inference"]
        self.assertEqual(contract.status, "experimental")
        self.assertEqual(contract.risk, "critical")
        self.assertIn("core/device_resource_reservations.py", contract.entrypoints)
        self.assertIn("tests/test_inference_jobs.py", contract.test_evidence)
        self.assertTrue(any("remains fail-closed" in item for item in contract.limitations))
        self.assertTrue(any("pre-claim reserve/bind coordinator" in item for item in contract.limitations))
        self.assertTrue(any("no distributed atomicity" in item for item in contract.limitations))

    def test_recurring_automation_contract_is_experimental_and_bounded(self):
        from core.capability_manifest import capability_manifest

        contracts = {item.capability_id: item for item in capability_manifest()}
        contract = contracts["recurring-automation"]
        self.assertEqual(contract.status, "experimental")
        self.assertIn("automation/recurring_automation_store.py", contract.entrypoints)
        self.assertIn("tests/test_recurring_automation_api.py", contract.test_evidence)
        self.assertTrue(any("does not start a background scheduler" in item
                            for item in contract.limitations))
        self.assertTrue(any("do not auto-approve" in item
                            for item in contract.limitations))

    def test_product_surface_inventory_is_complete_and_conservative(self):
        from core.capability_manifest import capability_manifest

        contracts = {item.capability_id: item for item in capability_manifest()}
        expected = {
            "provider-runtime", "conversation-api", "companion-foundation",
            "cli-assistant", "model-registry-evaluation", "paired-device-inference",
            "income-opportunity-pipeline",
            "native-desktop-application", "end-to-end-voice",
        }
        self.assertTrue(expected.issubset(contracts))
        self.assertEqual(contracts["native-desktop-application"].status, "planned")
        self.assertEqual(contracts["income-opportunity-pipeline"].status, "experimental")
        self.assertTrue(any("No live platform adapter" in item
                            for item in contracts["income-opportunity-pipeline"].limitations))
        self.assertTrue(any("not prove a persistent companion loop" in item
                            for item in contracts["companion-foundation"].limitations))

    def test_all_product_contract_evidence_paths_exist(self):
        from core.capability_manifest import capability_manifest

        errors = validate_manifest(
            capability_manifest(), repository_root=Path(__file__).resolve().parents[1]
        )
        self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()
