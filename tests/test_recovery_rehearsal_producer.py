"""Tests for controlled backup verification and isolated rehearsal evidence production."""
import hashlib
import unittest
from datetime import datetime, timedelta, timezone

from automation.recovery_rehearsal_evidence import RecoveryRehearsalEvidenceVerifier
from automation.recovery_rehearsal_producer import (
    BackupVerificationResult, IsolatedRehearsalResult, RecoveryRehearsalEvidenceProducer,
)


class MemoryArchive:
    supports_immutable_retention = True

    def __init__(self):
        self.objects = {}

    def put_immutable(self, *, object_key, content, retention_until, content_sha256, metadata):
        if object_key in self.objects:
            raise ValueError("immutable_object_exists")
        self.objects[object_key] = ("v1", content, retention_until)
        return {
            "object_key": object_key, "version_id": "v1",
            "content_sha256": content_sha256, "retention_until": retention_until.isoformat(),
        }

    def get(self, *, object_key, version_id):
        version, content, retention = self.objects[object_key]
        if version != version_id:
            raise ValueError("version_not_found")
        return content

    def get_retention_until(self, *, object_key, version_id):
        version, content, retention = self.objects[object_key]
        if version != version_id:
            raise ValueError("version_not_found")
        return retention


class BackupVerifier:
    def __init__(self, *, passed=True):
        self.passed = passed
        self.calls = 0

    def verify_backup(self, *, review):
        self.calls += 1
        return BackupVerificationResult(
            verified=self.passed, evidence_ref="backup/verified-run",
            backup_digest="a" * 64,
            verified_at=datetime(2026, 12, 7, 10, tzinfo=timezone.utc),
            independent_source_check=True,
        )


class RehearsalRunner:
    def __init__(self, *, passed=True):
        self.passed = passed
        self.calls = 0

    def run_rehearsal(self, *, review, backup):
        self.calls += 1
        return IsolatedRehearsalResult(
            passed=self.passed, environment_ref="environment/isolated-run",
            validation_sha256="c" * 64,
            started_at=datetime(2026, 12, 7, 10, 30, tzinfo=timezone.utc),
            completed_at=datetime(2026, 12, 7, 11, tzinfo=timezone.utc),
            isolation_attested=True, production_mutation_performed=False,
            provider_delivery_attempted=False,
        )


class RecoveryRehearsalProducerTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 7, 12, tzinfo=timezone.utc)
        self.review = {
            "review_id": "review-123", "decision": "approved_for_manual_recovery",
            "candidate_sequence": 7, "candidate_head_hash": "b" * 64,
            "assessment_sha256": "d" * 64,
        }
        self.archive = MemoryArchive()
        self.backup = BackupVerifier()
        self.runner = RehearsalRunner()
        self.producer = RecoveryRehearsalEvidenceProducer(
            backup_verifier=self.backup, rehearsal_runner=self.runner,
            archive=self.archive, signing_key=b"rehearsal-producer-key-material-32-bytes",
            key_id="rehearsal-prod-v1", retention_days=90,
        )

    def test_produces_signed_evidence_only_after_backup_and_isolated_rehearsal(self):
        result = self.producer.produce(review=self.review, now=self.now)
        self.assertEqual(self.backup.calls, 1)
        self.assertEqual(self.runner.calls, 1)
        self.assertEqual(result["review_id"], "review-123")
        self.assertEqual(result["candidate_sequence"], 7)
        self.assertEqual(result["verification"], "signed_manifest_archived_and_readback_verified")
        self.assertEqual(len(self.archive.objects), 1)
        receipt = result["receipt"]
        self.assertTrue(receipt["object_key"].startswith("yuki/recovery-rehearsals/"))
        self.assertEqual(receipt["content_sha256"], hashlib.sha256(
            self.archive.get(object_key=receipt["object_key"], version_id=receipt["version_id"])
        ).hexdigest())
        self.assertEqual(set(receipt), {"object_key", "version_id", "content_sha256", "retention_until"})
        verifier = RecoveryRehearsalEvidenceVerifier(
            archive=self.archive,
            signing_keys={"rehearsal-prod-v1": b"rehearsal-producer-key-material-32-bytes"},
            minimum_retention_days=30,
        )
        verified = verifier.verify(receipt=receipt, review=self.review, now=self.now)
        self.assertEqual(verified.run_id, result["run_id"])
        self.assertEqual(verified.candidate_head_hash, self.review["candidate_head_hash"])

    def test_failed_backup_stops_before_rehearsal(self):
        self.backup.passed = False
        with self.assertRaisesRegex(ValueError, "backup_verification_failed"):
            self.producer.produce(review=self.review, now=self.now)
        self.assertEqual(self.runner.calls, 0)
        self.assertEqual(self.archive.objects, {})

    def test_failed_rehearsal_does_not_archive_pass_evidence(self):
        self.runner.passed = False
        with self.assertRaisesRegex(ValueError, "isolated_rehearsal_failed"):
            self.producer.produce(review=self.review, now=self.now)
        self.assertEqual(self.archive.objects, {})

    def test_rejects_unattested_isolation_or_external_side_effects(self):
        from dataclasses import replace
        backup = self.backup.verify_backup(review=self.review)
        result = self.runner.run_rehearsal(review=self.review, backup=backup)
        self.runner.run_rehearsal = lambda **kwargs: replace(result, isolation_attested=False)
        with self.assertRaisesRegex(ValueError, "isolation_or_side_effect"):
            self.producer.produce(review=self.review, now=self.now)
        self.runner.run_rehearsal = lambda **kwargs: replace(result, production_mutation_performed=True)
        with self.assertRaisesRegex(ValueError, "isolation_or_side_effect"):
            self.producer.produce(review=self.review, now=self.now)
        self.assertEqual(self.archive.objects, {})

    def test_rejects_rehearsal_that_exceeds_configured_duration(self):
        from dataclasses import replace
        backup = self.backup.verify_backup(review=self.review)
        result = self.runner.run_rehearsal(review=self.review, backup=backup)
        s_started = datetime(2026, 12, 7, 10, tzinfo=timezone.utc)
        s_completed = datetime(2026, 12, 7, 11, 30, tzinfo=timezone.utc)
        self.runner.run_rehearsal = lambda **kwargs: replace(
            result, started_at=s_started, completed_at=s_completed
        )
        bounded = RecoveryRehearsalEvidenceProducer(
            backup_verifier=self.backup, rehearsal_runner=self.runner, archive=self.archive,
            signing_key=b"rehearsal-producer-key-material-32-bytes",
            key_id="rehearsal-prod-v1", max_rehearsal_seconds=60,
        )
        with self.assertRaisesRegex(ValueError, "execution_deadline_exceeded"):
            bounded.produce(review=self.review, now=self.now)
        self.assertEqual(self.archive.objects, {})

    def test_requires_approved_review_and_candidate_binding_fields(self):
        with self.assertRaisesRegex(ValueError, "review_not_approved"):
            self.producer.produce(review={**self.review, "decision": "deferred"}, now=self.now)
        with self.assertRaisesRegex(ValueError, "candidate_head_hash_invalid"):
            self.producer.produce(review={**self.review, "candidate_head_hash": "bad"}, now=self.now)

    def test_rejects_archive_retention_or_readback_tampering(self):
        class ShortRetentionArchive(MemoryArchive):
            def put_immutable(self, **kwargs):
                receipt = super().put_immutable(**kwargs)
                key = receipt["object_key"]
                version, content, retention = self.objects[key]
                short = self.now + timedelta(days=2)
                self.objects[key] = (version, content, short)
                receipt["retention_until"] = short.isoformat()
                return receipt
        archive = ShortRetentionArchive()
        archive.now = self.now
        producer = RecoveryRehearsalEvidenceProducer(
            backup_verifier=self.backup, rehearsal_runner=self.runner, archive=archive,
            signing_key=b"rehearsal-producer-key-material-32-bytes",
            key_id="rehearsal-prod-v1", retention_days=90,
        )
        with self.assertRaisesRegex(ValueError, "archive_retention_invalid"):
            producer.produce(review=self.review, now=self.now)


    def test_worker_readiness_gates_backup_and_is_rechecked_before_rehearsal(self):
        class Worker:
            def __init__(self, profile, argv):
                self.ready = False
                self.config = type("Config", (), {
                    "profile": profile,
                    "build_launcher": lambda _self: type("Launcher", (), {"build_argv": lambda _launcher: argv})(),
                })()
            @property
            def health(self):
                return {"status": "ready" if self.ready else "not_ready"}

        profile = object()
        argv = ("/usr/bin/container-runtime", "run", "pinned-image")
        command = type("Command", (), {"argv": argv, "profile": profile, "bind_execution_identity": lambda self, **identity: setattr(self, "identity", identity)})()
        self.backup.command = command
        self.runner.command = command
        worker = Worker(profile, argv)
        producer = RecoveryRehearsalEvidenceProducer(
            backup_verifier=self.backup, rehearsal_runner=self.runner,
            archive=self.archive, signing_key=b"rehearsal-producer-key-material-32-bytes",
            key_id="rehearsal-prod-v1", worker_host=worker,
        )
        with self.assertRaisesRegex(RuntimeError, "recovery_sandbox_worker_not_ready"):
            producer.produce(review=self.review, now=self.now)
        self.assertEqual(self.backup.calls, 0)
        self.assertEqual(self.runner.calls, 0)

        worker.ready = True
        original_verify = self.backup.verify_backup
        def verify_then_mark_worker_unready(*, review):
            result = original_verify(review=review)
            worker.ready = False
            return result
        self.backup.verify_backup = verify_then_mark_worker_unready
        with self.assertRaisesRegex(RuntimeError, "recovery_sandbox_worker_not_ready"):
            producer.produce(review=self.review, now=self.now)
        self.assertEqual(self.backup.calls, 1)
        self.assertEqual(self.runner.calls, 0)
        self.assertEqual(self.archive.objects, {})

    def test_worker_readiness_health_errors_fail_closed(self):
        class BrokenWorker:
            config = type("Config", (), {
                "profile": object(),
                "build_launcher": lambda _self: type("Launcher", (), {
                    "build_argv": lambda _launcher: ("/usr/bin/container-runtime", "run", "pinned-image")
                })(),
            })()
            @property
            def health(self):
                raise OSError("private runtime detail")
        profile = BrokenWorker.config.profile
        argv = BrokenWorker.config.build_launcher().build_argv()
        command = type("Command", (), {
            "argv": argv, "profile": profile,
            "bind_execution_identity": lambda self, **identity: setattr(self, "identity", identity),
        })()
        self.backup.command = command
        self.runner.command = command
        producer = RecoveryRehearsalEvidenceProducer(
            backup_verifier=self.backup, rehearsal_runner=self.runner,
            archive=self.archive, signing_key=b"rehearsal-producer-key-material-32-bytes",
            key_id="rehearsal-prod-v1", worker_host=BrokenWorker(),
        )
        with self.assertRaisesRegex(RuntimeError, "recovery_sandbox_worker_not_ready"):
            producer.produce(review=self.review, now=self.now)
        self.assertEqual(self.backup.calls, 0)


    def test_producer_holds_and_releases_durable_execution_lease(self):
        import tempfile
        from automation.recovery_execution_lease import RecoveryExecutionLeaseStore

        class Worker:
            def __init__(self, store):
                self.execution_lease_store = store
            config = type("Config", (), {
                "worker_host_id": "worker-a",
                "profile": object(),
                "build_launcher": lambda _self: type("Launcher", (), {
                    "build_argv": lambda _launcher: ("/usr/bin/container-runtime", "run", "pinned-image")
                })(),
            })()
            @property
            def health(self):
                return {"status": "ready"}

        profile = Worker.config.profile
        argv = Worker.config.build_launcher().build_argv()
        command = type("Command", (), {
            "argv": argv, "profile": profile,
            "bind_execution_identity": lambda self, **identity: setattr(self, "identity", identity),
        })()
        self.backup.command = command
        self.runner.command = command
        with tempfile.TemporaryDirectory() as directory:
            store = RecoveryExecutionLeaseStore(directory + "/lease.sqlite3")
            worker = Worker(store)
            producer = RecoveryRehearsalEvidenceProducer(
                backup_verifier=self.backup, rehearsal_runner=self.runner,
                archive=self.archive, signing_key=b"rehearsal-producer-key-material-32-bytes",
                key_id="rehearsal-prod-v1", worker_host=worker,
                execution_lease_store=store,
            )
            result = producer.produce(review=self.review, now=self.now)
            self.assertEqual(result["verification"], "signed_manifest_archived_and_readback_verified")
            self.assertEqual(store.health()["state"], "released")
            self.assertEqual([event["event_type"] for event in store.list_events()],
                             ["released", "acquired"])

    def test_failed_production_quarantines_execution_lease(self):
        import tempfile
        from automation.recovery_execution_lease import RecoveryExecutionLeaseStore

        class Worker:
            def __init__(self, store):
                self.execution_lease_store = store
            config = type("Config", (), {
                "worker_host_id": "worker-a", "profile": object(),
                "build_launcher": lambda _self: type("Launcher", (), {
                    "build_argv": lambda _launcher: ("/usr/bin/container-runtime", "run", "pinned-image")
                })(),
            })()
            @property
            def health(self):
                return {"status": "ready"}

        with tempfile.TemporaryDirectory() as directory:
            store = RecoveryExecutionLeaseStore(directory + "/lease.sqlite3")
            worker = Worker(store)
            profile = Worker.config.profile
            command = type("Command", (), {
                "argv": Worker.config.build_launcher().build_argv(), "profile": profile,
                "bind_execution_identity": lambda self, **identity: setattr(self, "identity", identity),
            })()
            self.backup.command = command
            self.runner.command = command
            self.runner.passed = False
            producer = RecoveryRehearsalEvidenceProducer(
                backup_verifier=self.backup, rehearsal_runner=self.runner,
                archive=self.archive, signing_key=b"rehearsal-producer-key-material-32-bytes",
                key_id="rehearsal-prod-v1", worker_host=worker,
                execution_lease_store=store,
            )
            with self.assertRaisesRegex(ValueError, "isolated_rehearsal_failed"):
                producer.produce(review=self.review, now=self.now)
            self.assertEqual(store.health()["state"], "quarantined")
            with self.assertRaisesRegex(RuntimeError, "recovery_execution_lease_quarantined"):
                store.acquire(worker_host_id="worker-b", now=self.now)

    def test_execution_lease_configuration_requires_worker_host(self):
        from automation.recovery_execution_lease import RecoveryExecutionLeaseStore
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            store = RecoveryExecutionLeaseStore(directory + "/lease.sqlite3")
            with self.assertRaisesRegex(ValueError, "recovery_execution_lease_requires_worker_host"):
                RecoveryRehearsalEvidenceProducer(
                    backup_verifier=self.backup, rehearsal_runner=self.runner,
                    archive=self.archive, signing_key=b"rehearsal-producer-key-material-32-bytes",
                    key_id="rehearsal-prod-v1", execution_lease_store=store,
                )


if __name__ == "__main__":
    unittest.main()
