import sqlite3
import tempfile
from contextlib import closing
import unittest
from pathlib import Path

from core.erasure_artifact_registry import (
    ErasureArtifactError,
    ErasureArtifactRegistry,
    ErasureArtifactValidationError,
)


class Fence:
    def __init__(self):
        self.allowed = set()

    def is_owner_work_fenced(self, *, owner_id, request_id):
        return (owner_id, request_id) in self.allowed


class ErasureArtifactRegistryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.fence = Fence()
        self.fence.allowed.add(("owner-a", "erase-a"))
        self.registry = ErasureArtifactRegistry(
            Path(self.temp.name) / "artifacts.sqlite3",
            work_fence_store=self.fence,
            inventory_verifier=lambda *args: True,
            deletion_receipt_verifier=lambda *args: True,
            destination_fence_verifier=lambda *args: True,
            destination_fence_status_verifier=lambda *args: True,
            clock=lambda: 1000,
        )

    def test_empty_explicit_category_selection_is_rejected(self):
        with self.assertRaisesRegex(ErasureArtifactValidationError, "categories_invalid"):
            self.registry.summary(
                owner_id="owner-a", request_id="erase-a", categories=set(),
            )

    def test_owner_and_request_identifiers_are_canonicalized_before_fence_lookup(self):
        result = self.registry.expect_destination(
            owner_id=" owner-a ", request_id=" erase-a ",
            destination_id="backup-canonical", category="backup",
        )
        self.assertEqual(result["destination_id"], "backup-canonical")
        summary = self.registry.summary(
            owner_id="owner-a", request_id="erase-a", categories={"backup"},
        )
        self.assertEqual(summary["destinations"], 1)

    def test_missing_expected_destination_never_verifies(self):
        result = self.registry.summary(
            owner_id="owner-a", request_id="erase-a", categories={"backup"}
        )
        self.assertFalse(result["inventory_complete"])
        self.assertEqual(result["missing_categories"], ["backup"])
        self.assertFalse(result["verified"])

    def test_every_selected_category_requires_its_own_destination_inventory(self):
        self.registry.expect_destination(
            owner_id="owner-a", request_id="erase-a",
            destination_id="oci-backup", category="backup",
        )
        self.registry.register_destination(
            owner_id="owner-a", request_id="erase-a",
            destination_id="oci-backup", category="backup",
            inventory_complete=True, inventory_evidence="backup-scan",
            writer_fence_evidence="backup-writer-fence",
        )
        result = self.registry.summary(
            owner_id="owner-a", request_id="erase-a",
            categories={"backup", "log"},
        )
        self.assertFalse(result["verified"])
        self.assertEqual(result["missing_categories"], ["log"])
        with self.assertRaisesRegex(ErasureArtifactError, "artifact_inventory_not_verified"):
            self.registry.seal_categories(
                owner_id="owner-a", request_id="erase-a",
                categories={"backup", "log"},
            )

    def test_complete_inventory_and_delete_receipt_verify(self):
        self.registry.expect_destination(
            owner_id="owner-a", request_id="erase-a",
            destination_id="oci-backup", category="backup",
        )
        self.registry.register_destination(
            owner_id="owner-a", request_id="erase-a",
            destination_id="oci-backup", category="backup",
            inventory_complete=True, inventory_evidence="scan-receipt-1",
            writer_fence_evidence="writer-fence-1",
        )
        artifact = self.registry.record_artifact(
            owner_id="owner-a", request_id="erase-a",
            destination_id="oci-backup", category="backup",
            artifact_locator="object://private/owner-a/snapshot-1",
        )
        pending = self.registry.summary(
            owner_id="owner-a", request_id="erase-a", categories={"backup"}
        )
        self.assertFalse(pending["verified"])
        deleted = self.registry.acknowledge_deleted(
            owner_id="owner-a", request_id="erase-a",
            destination_id="oci-backup", artifact_digest=artifact["artifact_digest"],
            evidence="provider-delete-receipt-1",
        )
        self.assertFalse(deleted["idempotent_replay"])
        replay = self.registry.acknowledge_deleted(
            owner_id="owner-a", request_id="erase-a",
            destination_id="oci-backup", artifact_digest=artifact["artifact_digest"],
            evidence="provider-delete-receipt-1",
        )
        self.assertTrue(replay["idempotent_replay"])
        self.assertTrue(self.registry.summary(
            owner_id="owner-a", request_id="erase-a", categories={"backup"}
        )["verified"])

    def test_deleted_receipt_replay_does_not_depend_on_live_provider(self):
        self.registry.expect_destination(
            owner_id="owner-a", request_id="erase-a",
            destination_id="oci-backup", category="backup",
        )
        self.registry.register_destination(
            owner_id="owner-a", request_id="erase-a",
            destination_id="oci-backup", category="backup",
            inventory_complete=True, inventory_evidence="scan-receipt",
            writer_fence_evidence="writer-fence",
        )
        artifact = self.registry.record_artifact(
            owner_id="owner-a", request_id="erase-a",
            destination_id="oci-backup", category="backup",
            artifact_locator="object://private/owner-a/snapshot",
        )
        first = self.registry.acknowledge_deleted(
            owner_id="owner-a", request_id="erase-a",
            destination_id="oci-backup", artifact_digest=artifact["artifact_digest"],
            evidence="provider-delete-receipt",
        )
        self.assertFalse(first["idempotent_replay"])
        self.registry.deletion_receipt_verifier = lambda *args: False
        replay = self.registry.acknowledge_deleted(
            owner_id="owner-a", request_id="erase-a",
            destination_id="oci-backup", artifact_digest=artifact["artifact_digest"],
            evidence="provider-now-unavailable",
        )
        self.assertTrue(replay["idempotent_replay"])
        self.assertEqual(replay["state"], "deleted")

    def test_incomplete_inventory_and_unexpected_artifact_fail_closed(self):
        self.registry.expect_destination(
            owner_id="owner-a", request_id="erase-a",
            destination_id="replica-1", category="replica",
        )
        self.registry.register_destination(
            owner_id="owner-a", request_id="erase-a",
            destination_id="replica-1", category="replica",
            inventory_complete=False, inventory_evidence="partial-scan",
            writer_fence_evidence="writer-fence-partial",
        )
        with self.assertRaisesRegex(ErasureArtifactError, "destination_not_registered"):
            self.registry.record_artifact(
                owner_id="owner-a", request_id="erase-a",
                destination_id="unknown", category="replica",
                artifact_locator="replica://owner-a/item",
            )
        self.assertFalse(self.registry.summary(
            owner_id="owner-a", request_id="erase-a", categories={"replica"}
        )["verified"])

    def test_legal_hold_rejects_non_finite_retention_deadlines(self):
        for retention_until in (float("nan"), float("inf"), float("-inf")):
            with self.subTest(retention_until=retention_until):
                with self.assertRaisesRegex(
                    ErasureArtifactValidationError, "retention_deadline_invalid"
                ):
                    self.registry.record_artifact(
                        owner_id="owner-a", request_id="erase-a",
                        destination_id="audit-logs", category="log",
                        artifact_locator=f"log://owner-a/non-finite-{repr(retention_until)}",
                        legal_hold_ref="hold-2026",
                        retention_until=retention_until,
                    )

    def test_legal_hold_blocks_delete_until_retention_expiry(self):
        self.registry.expect_destination(
            owner_id="owner-a", request_id="erase-a",
            destination_id="audit-logs", category="log",
        )
        self.registry.register_destination(
            owner_id="owner-a", request_id="erase-a",
            destination_id="audit-logs", category="log",
            inventory_complete=True, inventory_evidence="audit-scan",
            writer_fence_evidence="writer-fence-audit",
        )
        artifact = self.registry.record_artifact(
            owner_id="owner-a", request_id="erase-a",
            destination_id="audit-logs", category="log",
            artifact_locator="log://owner-a/event-1",
            legal_hold_ref="hold-2026", retention_until=2000,
        )
        with self.assertRaisesRegex(ErasureArtifactError, "legal_hold_prevents"):
            self.registry.acknowledge_deleted(
                owner_id="owner-a", request_id="erase-a",
                destination_id="audit-logs", artifact_digest=artifact["artifact_digest"],
                evidence="premature-delete",
            )
        self.assertFalse(self.registry.summary(
            owner_id="owner-a", request_id="erase-a", categories={"log"}
        )["verified"])

    def test_unverified_inventory_and_deletion_receipts_are_rejected(self):
        registry = ErasureArtifactRegistry(
            Path(self.temp.name) / "reject.sqlite3",
            work_fence_store=self.fence,
            inventory_verifier=lambda *args: False,
            deletion_receipt_verifier=lambda *args: False,
            destination_fence_verifier=lambda *args: True,
            destination_fence_status_verifier=lambda *args: True,
            clock=lambda: 1000,
        )
        registry.expect_destination(
            owner_id="owner-a", request_id="erase-a",
            destination_id="backup-2", category="backup",
        )
        with self.assertRaisesRegex(ErasureArtifactError, "inventory_evidence_unverified"):
            registry.register_destination(
                owner_id="owner-a", request_id="erase-a",
                destination_id="backup-2", category="backup",
                inventory_complete=True, inventory_evidence="forged-scan",
                writer_fence_evidence="writer-fence-forged",
            )
        receipt_registry = ErasureArtifactRegistry(
            Path(self.temp.name) / "receipt-reject.sqlite3",
            work_fence_store=self.fence,
            inventory_verifier=lambda *args: True,
            deletion_receipt_verifier=lambda *args: False,
            destination_fence_verifier=lambda *args: True,
            destination_fence_status_verifier=lambda *args: True,
            clock=lambda: 1000,
        )
        receipt_registry.expect_destination(
            owner_id="owner-a", request_id="erase-a",
            destination_id="backup-3", category="backup",
        )
        unfenced_registry = ErasureArtifactRegistry(
            Path(self.temp.name) / "unfenced.sqlite3",
            work_fence_store=self.fence,
            inventory_verifier=lambda *args: True,
            deletion_receipt_verifier=lambda *args: True,
            destination_fence_verifier=lambda *args: False,
            destination_fence_status_verifier=lambda *args: True,
            clock=lambda: 1000,
        )
        unfenced_registry.expect_destination(
            owner_id="owner-a", request_id="erase-a",
            destination_id="backup-4", category="backup",
        )
        with self.assertRaisesRegex(ErasureArtifactError, "destination_writer_fence_unverified"):
            unfenced_registry.register_destination(
                owner_id="owner-a", request_id="erase-a",
                destination_id="backup-4", category="backup",
                inventory_complete=True, inventory_evidence="scan",
                writer_fence_evidence="unverified-writer-fence",
            )

        receipt_registry.register_destination(
            owner_id="owner-a", request_id="erase-a",
            destination_id="backup-3", category="backup",
            inventory_complete=True, inventory_evidence="valid-scan",
            writer_fence_evidence="writer-fence-valid",
        )
        artifact = receipt_registry.record_artifact(
            owner_id="owner-a", request_id="erase-a",
            destination_id="backup-3", category="backup",
            artifact_locator="backup://owner-a/snapshot-2",
        )
        with self.assertRaisesRegex(ErasureArtifactError, "deletion_receipt_unverified"):
            receipt_registry.acknowledge_deleted(
                owner_id="owner-a", request_id="erase-a",
                destination_id="backup-3", artifact_digest=artifact["artifact_digest"],
                evidence="forged-delete-receipt",
            )

    def test_unexpected_destination_cannot_claim_inventory_complete(self):
        with self.assertRaisesRegex(ErasureArtifactError, "destination_not_expected_by_trusted_inventory"):
            self.registry.register_destination(
                owner_id="owner-a", request_id="erase-a",
                destination_id="unconfigured-backup", category="backup",
                inventory_complete=True, inventory_evidence="unconfigured-scan",
                writer_fence_evidence="writer-fence-unconfigured",
            )
        self.assertFalse(self.registry.summary(
            owner_id="owner-a", request_id="erase-a", categories={"backup"}
        )["verified"])

    def test_optional_destinations_and_nonrequired_artifacts_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "every_erasure_destination_must_be_required"):
            self.registry.expect_destination(
                owner_id="owner-a", request_id="erase-a",
                destination_id="optional-replica", category="replica", required=False,
            )
        self.registry.expect_destination(
            owner_id="owner-a", request_id="erase-a",
            destination_id="required-replica", category="replica",
        )
        self.registry.register_destination(
            owner_id="owner-a", request_id="erase-a",
            destination_id="required-replica", category="replica",
            inventory_complete=True, inventory_evidence="replica-scan",
            writer_fence_evidence="writer-fence-replica",
        )
        with self.assertRaisesRegex(ValueError, "every_discovered_artifact_must_be_required"):
            self.registry.record_artifact(
                owner_id="owner-a", request_id="erase-a",
                destination_id="required-replica", category="replica",
                artifact_locator="replica://owner-a/object", required=False,
            )

    def test_verified_category_seal_prevents_late_inventory_mutation(self):
        self.registry.expect_destination(
            owner_id="owner-a", request_id="erase-a",
            destination_id="oci-backup", category="backup",
        )
        self.registry.register_destination(
            owner_id="owner-a", request_id="erase-a",
            destination_id="oci-backup", category="backup",
            inventory_complete=True, inventory_evidence="complete-scan",
            writer_fence_evidence="durable-writer-fence",
        )
        artifact = self.registry.record_artifact(
            owner_id="owner-a", request_id="erase-a",
            destination_id="oci-backup", category="backup",
            artifact_locator="object://private/owner-a/snapshot-final",
        )
        with self.assertRaisesRegex(ErasureArtifactError, "artifact_deletion_not_verified"):
            self.registry.seal_categories(
                owner_id="owner-a", request_id="erase-a", categories={"backup"},
            )
        self.registry.acknowledge_deleted(
            owner_id="owner-a", request_id="erase-a",
            destination_id="oci-backup", artifact_digest=artifact["artifact_digest"],
            evidence="verified-delete-receipt",
        )
        sealed = self.registry.seal_categories(
            owner_id="owner-a", request_id="erase-a", categories={"backup"},
        )
        self.assertTrue(sealed["verified"])
        self.assertEqual(sealed["sealed_categories"], ["backup"])
        with self.assertRaisesRegex(ErasureArtifactError, "artifact_category_inventory_sealed"):
            self.registry.expect_destination(
                owner_id="owner-a", request_id="erase-a",
                destination_id="late-replica", category="backup",
            )
        with self.assertRaisesRegex(ErasureArtifactError, "artifact_category_inventory_sealed"):
            self.registry.record_artifact(
                owner_id="owner-a", request_id="erase-a",
                destination_id="oci-backup", category="backup",
                artifact_locator="object://private/owner-a/late-snapshot",
            )
        final_summary = self.registry.summary(
            owner_id="owner-a", request_id="erase-a", categories={"backup"},
        )
        self.assertTrue(final_summary["verified"])
        self.assertEqual(final_summary["sealed_categories"], ["backup"])

    def test_writes_require_matching_owner_fence(self):
        self.fence.allowed.clear()
        with self.assertRaisesRegex(PermissionError, "matching_owner_work_fence_required"):
            self.registry.expect_destination(
                owner_id="owner-a", request_id="erase-a",
                destination_id="oci-backup", category="backup",
            )


    def test_legacy_destination_table_migrates_writer_fence_digest(self):
        database = Path(self.temp.name) / "legacy-artifacts.sqlite3"
        with closing(sqlite3.connect(database)) as db:
            with closing(db.cursor()) as cursor:
                cursor.execute("""
                    CREATE TABLE erasure_artifact_destinations (
                        owner_id TEXT NOT NULL,
                        request_id TEXT NOT NULL,
                        destination_id TEXT NOT NULL,
                        category TEXT NOT NULL,
                        inventory_complete INTEGER NOT NULL,
                        inventory_evidence_digest TEXT NOT NULL,
                        updated_at REAL NOT NULL,
                        PRIMARY KEY(owner_id, request_id, destination_id)
                    )
                """)
            db.commit()
        migrated_registry = ErasureArtifactRegistry(
            database,
            work_fence_store=self.fence,
            inventory_verifier=lambda *args: True,
            deletion_receipt_verifier=lambda *args: True,
            destination_fence_verifier=lambda *args: True,
            destination_fence_status_verifier=lambda *args: True,
            clock=lambda: 1000,
        )
        with closing(sqlite3.connect(database)) as db:
            with closing(db.cursor()) as cursor:
                cursor.execute(
                    "PRAGMA table_info(erasure_artifact_destinations)"
                )
                columns = {row[1] for row in cursor.fetchall()}
        del migrated_registry
        self.assertIn("writer_fence_evidence_digest", columns)


    def test_inventory_verification_requires_write_fence_to_remain_active(self):
        active = {"value": True}
        registry = ErasureArtifactRegistry(
            Path(self.temp.name) / "fence-lifecycle.sqlite3",
            work_fence_store=self.fence,
            inventory_verifier=lambda *args: True,
            deletion_receipt_verifier=lambda *args: True,
            destination_fence_verifier=lambda *args: True,
            destination_fence_status_verifier=lambda *args: active["value"],
            clock=lambda: 1000,
        )
        registry.expect_destination(
            owner_id="owner-a", request_id="erase-a",
            destination_id="oci-backup", category="backup",
        )
        registry.register_destination(
            owner_id="owner-a", request_id="erase-a",
            destination_id="oci-backup", category="backup",
            inventory_complete=True, inventory_evidence="scan-receipt",
            writer_fence_evidence="durable-writer-fence",
        )
        self.assertTrue(registry.summary(
            owner_id="owner-a", request_id="erase-a", categories={"backup"}
        )["inventory_complete"])
        active["value"] = False
        invalidated = registry.summary(
            owner_id="owner-a", request_id="erase-a", categories={"backup"}
        )
        self.assertFalse(invalidated["inventory_complete"])
        self.assertEqual(invalidated["destinations_incomplete"], 1)
        self.assertFalse(invalidated["verified"])

    def test_write_fence_status_verifier_exceptions_fail_closed(self):
        def unavailable(*args):
            raise RuntimeError("provider unavailable")

        registry = ErasureArtifactRegistry(
            Path(self.temp.name) / "fence-status-error.sqlite3",
            work_fence_store=self.fence,
            inventory_verifier=lambda *args: True,
            deletion_receipt_verifier=lambda *args: True,
            destination_fence_verifier=lambda *args: True,
            destination_fence_status_verifier=unavailable,
            clock=lambda: 1000,
        )
        registry.expect_destination(
            owner_id="owner-a", request_id="erase-a",
            destination_id="replica-2", category="replica",
        )
        registry.register_destination(
            owner_id="owner-a", request_id="erase-a",
            destination_id="replica-2", category="replica",
            inventory_complete=True, inventory_evidence="scan",
            writer_fence_evidence="writer-fence",
        )
        self.assertFalse(registry.summary(
            owner_id="owner-a", request_id="erase-a", categories={"replica"}
        )["verified"])


    def _registry_with_mutable_destination_fence(self, filename):
        active = {"value": True}
        registry = ErasureArtifactRegistry(
            Path(self.temp.name) / filename,
            work_fence_store=self.fence,
            inventory_verifier=lambda *args: True,
            deletion_receipt_verifier=lambda *args: True,
            destination_fence_verifier=lambda *args: True,
            destination_fence_status_verifier=lambda *args: active["value"],
            clock=lambda: 1000,
        )
        registry.expect_destination(
            owner_id="owner-a", request_id="erase-a",
            destination_id="oci-backup", category="backup",
        )
        registry.register_destination(
            owner_id="owner-a", request_id="erase-a",
            destination_id="oci-backup", category="backup",
            inventory_complete=True, inventory_evidence="complete-scan",
            writer_fence_evidence="durable-writer-fence",
        )
        return registry, active

    def test_artifact_registration_rejects_expired_destination_writer_fence(self):
        registry, active = self._registry_with_mutable_destination_fence(
            "artifact-write-expired-fence.sqlite3"
        )
        active["value"] = False
        with self.assertRaisesRegex(
            ErasureArtifactError, "destination_writer_fence_inactive"
        ):
            registry.record_artifact(
                owner_id="owner-a", request_id="erase-a",
                destination_id="oci-backup", category="backup",
                artifact_locator="object://private/owner-a/late-object",
            )
        self.assertEqual(
            registry.summary(
                owner_id="owner-a", request_id="erase-a", categories={"backup"},
            )["pending"],
            0,
        )

    def test_delete_receipt_rejected_after_destination_writer_fence_expires(self):
        registry, active = self._registry_with_mutable_destination_fence(
            "artifact-delete-expired-fence.sqlite3"
        )
        artifact = registry.record_artifact(
            owner_id="owner-a", request_id="erase-a",
            destination_id="oci-backup", category="backup",
            artifact_locator="object://private/owner-a/to-delete",
        )
        active["value"] = False
        with self.assertRaisesRegex(
            ErasureArtifactError, "destination_writer_fence_inactive"
        ):
            registry.acknowledge_deleted(
                owner_id="owner-a", request_id="erase-a",
                destination_id="oci-backup",
                artifact_digest=artifact["artifact_digest"],
                evidence="provider-delete-receipt",
            )
        summary = registry.summary(
            owner_id="owner-a", request_id="erase-a", categories={"backup"},
        )
        self.assertEqual(summary["pending"], 1)
        self.assertFalse(summary["verified"])



if __name__ == "__main__":
    unittest.main()
