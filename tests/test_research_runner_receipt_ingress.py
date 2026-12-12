from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import time

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from evaluation.candidate_registry import CandidateRegistry
from evaluation.execution_coordinator import ResearchExecutionCoordinator
from evaluation.execution_receipt_store import ExecutionReceiptStore
from core.sandbox_runtime import SandboxRuntimeError
from evaluation.model_eval import EvalCase, ModelEvaluator
from evaluation.research_experiments import ResearchExperimentJournal
from evaluation.research_runner_identity_rotation import RotatingSQLiteResearchRunnerIdentityRegistry
from evaluation.research_runner_receipt_ingress import (
    AuthenticatedResearchRunnerPeer,
    AuthenticatedResearchReceiptIngress,
    AuthorizedResearchRunner,
    SQLiteResearchRunnerIdentityRegistry,
)
from evaluation.run_store import EvaluationRunStore


def _sha(value: bytes | str) -> str:
    return hashlib.sha256(value.encode() if isinstance(value, str) else value).hexdigest()


class _Registry:
    def __init__(self, fingerprint: str, spiffe: str, mapping: AuthorizedResearchRunner):
        self.fingerprint, self.spiffe, self.mapping = fingerprint, spiffe, mapping

    def authorize(self, *, certificate_sha256: str, spiffe_id: str):
        if (certificate_sha256, spiffe_id) != (self.fingerprint, self.spiffe):
            raise PermissionError("runner_identity_not_registered")
        return self.mapping


def test_sqlite_runner_ingress_requires_shared_database_for_atomic_revocation(tmp_path):
    from evaluation.research_runner_receipt_ingress import SQLiteResearchRunnerIdentityRegistry

    public_key = bytes(range(32))
    separate_registry = SQLiteResearchRunnerIdentityRegistry(tmp_path / "identities.sqlite3")
    separate_receipts = ExecutionReceiptStore(
        tmp_path / "receipts.sqlite3", trusted_runner_keys={"key-1": public_key},
    )
    with pytest.raises(ValueError, match="must_share_database"):
        AuthenticatedResearchReceiptIngress(
            identities=separate_registry, receipts=separate_receipts,
        )

    shared_path = tmp_path / "shared-control-plane.sqlite3"
    shared_registry = SQLiteResearchRunnerIdentityRegistry(shared_path)
    shared_receipts = ExecutionReceiptStore(
        shared_path, trusted_runner_keys={"key-1": public_key},
    )
    ingress = AuthenticatedResearchReceiptIngress(
        identities=shared_registry, receipts=shared_receipts,
    )
    assert ingress._identities is shared_registry
    assert ingress._receipts is shared_receipts


def test_runner_ingress_binds_mtls_identity_challenge_and_signed_receipt(tmp_path):
    owner = "owner-a"
    source = b"immutable candidate"
    candidate_digest = _sha(source)
    benchmark_digest = _sha("benchmark-v1")
    runs = EvaluationRunStore(tmp_path / "runs.sqlite3")
    report = ModelEvaluator().run(
        "candidate-1", lambda _: "bounded output", [EvalCase("case-1", "reasoning", "Evaluate")],
    )
    run = runs.record(
        owner_id=owner, idempotency_key="run-1", benchmark_id="benchmark-1",
        benchmark_version=1, benchmark_digest=benchmark_digest,
        candidate_id="candidate-1", candidate_digest=candidate_digest,
        provider_id="local", model_id="test", environment={}, report=report,
    )
    candidates = CandidateRegistry(tmp_path / "candidates.sqlite3")
    candidates.register_artifact(owner_id=owner, candidate_id="candidate-1", artifact_type="source", artifact_bytes=source)
    private = Ed25519PrivateKey.generate()
    public = private.public_key().public_bytes(
        encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw,
    )
    receipts = ExecutionReceiptStore(tmp_path / "receipts.sqlite3", trusted_runner_keys={"key-1": public})
    config_digest, manifest_digest = _sha("runner-config"), _sha("manifest")
    journal = ResearchExperimentJournal(
        tmp_path / "experiments.sqlite3", evaluation_run_store=runs,
        candidate_registry=candidates, execution_receipt_store=receipts,
        trusted_runner_id="runner-1", trusted_runner_key_id="key-1",
        runner_config_digest=config_digest, manifest_digest=manifest_digest,
    )
    experiment = journal.create(
        owner_id=owner, idempotency_key="experiment-1", hypothesis="H",
        objective="O", benchmark_id="benchmark-1", benchmark_version=1,
        benchmark_digest=benchmark_digest, baseline_candidate_id="baseline",
        candidate_id="candidate-1", candidate_digest=candidate_digest,
    )
    journal.transition(owner_id=owner, experiment_id=experiment.experiment_id, to_status="queued")
    journal.transition(owner_id=owner, experiment_id=experiment.experiment_id, to_status="running")
    coordinator = ResearchExecutionCoordinator(journal=journal, evaluation_runs=runs, receipts=receipts)
    now = int(time.time())
    challenge = coordinator.issue_challenge(
        owner_id=owner, experiment_id=experiment.experiment_id,
        evaluation_run_id=run.run_id, now_unix=now - 1,
    )
    claims = {
        "schema_version": 2, "key_id": "key-1", "nonce": challenge.nonce,
        "owner_id": owner, "experiment_id": experiment.experiment_id,
        "evaluation_run_id": run.run_id, "candidate_id": "candidate-1",
        "candidate_digest": candidate_digest, "benchmark_id": "benchmark-1",
        "benchmark_version": 1, "benchmark_digest": benchmark_digest,
        "runner_id": "runner-1", "runner_version": "1.0",
        "runner_config_digest": config_digest, "manifest_digest": manifest_digest,
        "runtime_instance_id": "runtime-1", "status": "succeeded",
        "started_at_unix": now - 1, "completed_at_unix": now,
        "output_digest": _sha("output"), "metrics_digest": _sha("metrics"),
    }
    payload = json.dumps(claims, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")
    envelope = json.dumps({
        "schema_version": 1, "nonce": challenge.nonce,
        "payload": base64.b64encode(payload).decode("ascii"),
        "signature": base64.b64encode(private.sign(payload)).decode("ascii"),
    }, sort_keys=True, separators=(",", ":")).encode("ascii")
    fingerprint = _sha("client-certificate")
    spiffe = "spiffe://yuki.internal/yuki/research-runner/runner-1"
    ingress = AuthenticatedResearchReceiptIngress(
        identities=_Registry(fingerprint, spiffe, AuthorizedResearchRunner(owner, "runner-1", "key-1")),
        receipts=receipts,
    )
    with pytest.raises(PermissionError):
        ingress.receive(
            authenticated_peer=AuthenticatedResearchRunnerPeer(_sha("other-cert"), spiffe),
            envelope=envelope,
        )
    stored = ingress.receive(
        authenticated_peer=AuthenticatedResearchRunnerPeer(fingerprint, spiffe),
        envelope=envelope,
    )
    assert stored.owner_id == owner
    assert stored.runner_id == "runner-1"
    assert stored.evaluation_run_id == run.run_id
    # A lost 200 response may cause the runner to submit the exact signed
    # envelope again. It must resolve to the original immutable receipt.
    retried = ingress.receive(
        authenticated_peer=AuthenticatedResearchRunnerPeer(fingerprint, spiffe),
        envelope=envelope,
    )
    assert retried.receipt_id == stored.receipt_id
    assert retried.payload_digest == stored.payload_digest
    # Simultaneous exact retransmissions must converge on the same immutable row.
    with ThreadPoolExecutor(max_workers=2) as pool:
        concurrent = list(pool.map(
            lambda _: ingress.receive(
                authenticated_peer=AuthenticatedResearchRunnerPeer(fingerprint, spiffe),
                envelope=envelope,
            ),
            range(2),
        ))
    assert {item.receipt_id for item in concurrent} == {stored.receipt_id}
    assert {item.payload_digest for item in concurrent} == {stored.payload_digest}

    class RevokedBetweenChecks:
        def __init__(self):
            self.calls = 0

        def authorize(self, *, certificate_sha256, spiffe_id):
            self.calls += 1
            if self.calls == 1:
                return AuthorizedResearchRunner(owner, "runner-1", "key-1")
            raise PermissionError("runner_identity_revoked")

    revocation_race_ingress = AuthenticatedResearchReceiptIngress(
        identities=RevokedBetweenChecks(), receipts=receipts,
    )
    with pytest.raises(PermissionError, match="revoked"):
        revocation_race_ingress.receive(
            authenticated_peer=AuthenticatedResearchRunnerPeer(fingerprint, spiffe),
            envelope=envelope,
        )
    altered_envelope = json.dumps({
        "schema_version": 1, "nonce": challenge.nonce,
        "payload": base64.b64encode(payload + b" ").decode("ascii"),
        "signature": base64.b64encode(private.sign(payload + b" ")).decode("ascii"),
    }, sort_keys=True, separators=(",", ":")).encode("ascii")
    with pytest.raises(SandboxRuntimeError):
        ingress.receive(
            authenticated_peer=AuthenticatedResearchRunnerPeer(fingerprint, spiffe),
            envelope=altered_envelope,
        )
    completed = coordinator.complete(
        owner_id=owner, experiment_id=experiment.experiment_id,
        evaluation_run_id=run.run_id, receipt_id=stored.receipt_id,
    )
    assert completed.status == "evaluated"


def test_operator_runner_registry_revocation_fails_closed(tmp_path):
    fingerprint = _sha("runner-cert")
    spiffe = "spiffe://yuki.internal/yuki/research-runner/runner-1"
    registry = SQLiteResearchRunnerIdentityRegistry(tmp_path / "runner-identities.sqlite3")
    registry.register(
        certificate_sha256=fingerprint, spiffe_id=spiffe,
        owner_id="owner-a", runner_id="runner-1", key_id="key-1",
        now_unix=100,
    )
    assert registry.authorize(
        certificate_sha256=fingerprint, spiffe_id=spiffe,
    ) == AuthorizedResearchRunner("owner-a", "runner-1", "key-1")
    registry.revoke(certificate_sha256=fingerprint, now_unix=101)
    with pytest.raises(PermissionError, match="not_active"):
        registry.authorize(certificate_sha256=fingerprint, spiffe_id=spiffe)
    with pytest.raises(KeyError):
        registry.revoke(certificate_sha256=fingerprint, now_unix=102)

def test_runner_registry_rejects_revocation_before_registration_time(tmp_path):
    fingerprint = _sha("runner-cert-monotonic")
    spiffe = "spiffe://yuki.internal/yuki/research-runner/runner-2"
    registry = SQLiteResearchRunnerIdentityRegistry(tmp_path / "runner-identities.sqlite3")
    registry.register(
        certificate_sha256=fingerprint, spiffe_id=spiffe,
        owner_id="owner-a", runner_id="runner-2", key_id="key-2",
        now_unix=200,
    )
    with pytest.raises(ValueError, match="precedes_registration"):
        registry.revoke(certificate_sha256=fingerprint, now_unix=199)
    assert registry.authorize(
        certificate_sha256=fingerprint, spiffe_id=spiffe,
    ) == AuthorizedResearchRunner("owner-a", "runner-2", "key-2")
    registry.revoke(certificate_sha256=fingerprint, now_unix=200)
    with pytest.raises(PermissionError, match="not_active"):
        registry.authorize(certificate_sha256=fingerprint, spiffe_id=spiffe)


def test_runner_registry_records_immutable_lifecycle_events_atomically(tmp_path):
    fingerprint = _sha("runner-cert-audit")
    spiffe = "spiffe://yuki.internal/yuki/research-runner/runner-audit"
    path = tmp_path / "runner-identities-audit.sqlite3"
    registry = SQLiteResearchRunnerIdentityRegistry(path)
    registry.register(
        certificate_sha256=fingerprint, spiffe_id=spiffe,
        owner_id="owner-a", runner_id="runner-audit", key_id="key-a",
        now_unix=300,
    )
    registry.revoke(certificate_sha256=fingerprint, now_unix=301)

    import sqlite3
    with sqlite3.connect(path) as db:
        events = db.execute(
            """SELECT action,occurred_at_unix,owner_id,runner_id,key_id
            FROM research_runner_identity_events
            WHERE certificate_sha256=? ORDER BY event_id""",
            (fingerprint,),
        ).fetchall()
        assert events == [
            ("registered", 300, "owner-a", "runner-audit", "key-a"),
            ("revoked", 301, "owner-a", "runner-audit", "key-a"),
        ]
        with pytest.raises(sqlite3.IntegrityError, match="event_immutable"):
            db.execute(
                "UPDATE research_runner_identity_events SET action='revoked' WHERE certificate_sha256=?",
                (fingerprint,),
            )
        db.rollback()

def test_runner_identity_audit_hash_chain_detects_event_tampering(tmp_path):
    fingerprint = _sha("runner-cert-chain")
    spiffe = "spiffe://yuki.internal/yuki/research-runner/runner-chain"
    path = tmp_path / "runner-identities-chain.sqlite3"
    registry = SQLiteResearchRunnerIdentityRegistry(path)
    registry.register(
        certificate_sha256=fingerprint, spiffe_id=spiffe,
        owner_id="owner-a", runner_id="runner-chain", key_id="key-chain",
        now_unix=400,
    )
    registry.revoke(certificate_sha256=fingerprint, now_unix=401)
    assert registry.verify_identity_audit_chain() == {"valid": True, "event_count": 2}

    import sqlite3
    with sqlite3.connect(path) as db:
        db.execute(
            "DROP TRIGGER research_runner_identity_events_no_update"
        )
        db.execute(
            "UPDATE research_runner_identity_events SET owner_id='tampered' WHERE event_id=1"
        )
    with pytest.raises(RuntimeError, match="audit_event_digest_invalid"):
        registry.verify_identity_audit_chain()



def test_runner_identity_certificate_rotation_preserves_principal_and_audit_history(tmp_path):
    path = tmp_path / "runner-identities-rotation.sqlite3"
    old_fingerprint = _sha("runner-old-cert")
    new_fingerprint = _sha("runner-new-cert")
    spiffe = "spiffe://yuki.internal/yuki/research-runner/runner-rotation"

    # Provision with the previous schema first, then exercise the additive
    # migration that removes the historical global SPIFFE uniqueness rule.
    legacy_registry = SQLiteResearchRunnerIdentityRegistry(path)
    legacy_registry.register(
        certificate_sha256=old_fingerprint, spiffe_id=spiffe,
        owner_id="owner-a", runner_id="runner-rotation", key_id="key-rotation",
        now_unix=500,
    )
    registry = RotatingSQLiteResearchRunnerIdentityRegistry(path)
    registry.rotate(
        old_certificate_sha256=old_fingerprint,
        new_certificate_sha256=new_fingerprint,
        spiffe_id=spiffe, owner_id="owner-a", runner_id="runner-rotation",
        key_id="key-rotation", now_unix=501,
    )

    with pytest.raises(PermissionError, match="not_active"):
        registry.authorize(certificate_sha256=old_fingerprint, spiffe_id=spiffe)
    assert registry.authorize(
        certificate_sha256=new_fingerprint, spiffe_id=spiffe,
    ) == AuthorizedResearchRunner("owner-a", "runner-rotation", "key-rotation")
    assert registry.verify_identity_audit_chain() == {"valid": True, "event_count": 3}

    import sqlite3
    with sqlite3.connect(path) as db:
        identities = db.execute(
            """SELECT certificate_sha256,active,created_at_unix,revoked_at_unix
            FROM research_runner_identities ORDER BY created_at_unix,certificate_sha256"""
        ).fetchall()
        events = db.execute(
            """SELECT action,certificate_sha256 FROM research_runner_identity_events
            ORDER BY event_id"""
        ).fetchall()
    assert (old_fingerprint, 0, 500, 501) in identities
    assert (new_fingerprint, 1, 501, None) in identities
    assert events[-2:] == [
        ("revoked", old_fingerprint),
        ("registered", new_fingerprint),
    ]


def test_runner_identity_rotation_failure_keeps_old_certificate_active(tmp_path):
    path = tmp_path / "runner-identities-rotation-rollback.sqlite3"
    old_fingerprint = _sha("runner-old-cert-rollback")
    new_fingerprint = _sha("runner-new-cert-rollback")
    spiffe = "spiffe://yuki.internal/yuki/research-runner/runner-rollback"
    registry = RotatingSQLiteResearchRunnerIdentityRegistry(path)
    registry.register(
        certificate_sha256=old_fingerprint, spiffe_id=spiffe,
        owner_id="owner-a", runner_id="runner-rollback", key_id="key-rollback",
        now_unix=600,
    )

    with pytest.raises(PermissionError, match="principal_mismatch"):
        registry.rotate(
            old_certificate_sha256=old_fingerprint,
            new_certificate_sha256=new_fingerprint,
            spiffe_id=spiffe, owner_id="other-owner", runner_id="runner-rollback",
            key_id="key-rollback", now_unix=601,
        )
    assert registry.authorize(
        certificate_sha256=old_fingerprint, spiffe_id=spiffe,
    ) == AuthorizedResearchRunner("owner-a", "runner-rollback", "key-rollback")
    with pytest.raises(PermissionError, match="not_active"):
        registry.authorize(certificate_sha256=new_fingerprint, spiffe_id=spiffe)
    assert registry.verify_identity_audit_chain() == {"valid": True, "event_count": 1}


def test_runner_identity_rotation_rejects_backdated_and_reused_certificates(tmp_path):
    path = tmp_path / "runner-identities-rotation-validation.sqlite3"
    old_fingerprint = _sha("runner-old-cert-validation")
    new_fingerprint = _sha("runner-new-cert-validation")
    spiffe = "spiffe://yuki.internal/yuki/research-runner/runner-validation"
    registry = RotatingSQLiteResearchRunnerIdentityRegistry(path)
    registry.register(
        certificate_sha256=old_fingerprint, spiffe_id=spiffe,
        owner_id="owner-a", runner_id="runner-validation", key_id="key-validation",
        now_unix=700,
    )
    with pytest.raises(ValueError, match="precedes_registration"):
        registry.rotate(
            old_certificate_sha256=old_fingerprint,
            new_certificate_sha256=new_fingerprint,
            spiffe_id=spiffe, owner_id="owner-a", runner_id="runner-validation",
            key_id="key-validation", now_unix=699,
        )
    registry.rotate(
        old_certificate_sha256=old_fingerprint,
        new_certificate_sha256=new_fingerprint,
        spiffe_id=spiffe, owner_id="owner-a", runner_id="runner-validation",
        key_id="key-validation", now_unix=701,
    )
    with pytest.raises(ValueError, match="already_seen"):
        registry.rotate(
            old_certificate_sha256=new_fingerprint,
            new_certificate_sha256=old_fingerprint,
            spiffe_id=spiffe, owner_id="owner-a", runner_id="runner-validation",
            key_id="key-validation", now_unix=702,
        )



def test_runner_identity_rotation_migration_is_idempotent_and_limits_active_principals(tmp_path):
    path = tmp_path / "runner-identities-rotation-idempotent.sqlite3"
    fingerprint = _sha("runner-rotation-idempotent")
    spiffe = "spiffe://yuki.internal/yuki/research-runner/runner-idempotent"
    first = RotatingSQLiteResearchRunnerIdentityRegistry(path)
    first.register(
        certificate_sha256=fingerprint, spiffe_id=spiffe,
        owner_id="owner-a", runner_id="runner-idempotent", key_id="key-idempotent",
        now_unix=800,
    )

    # Reopening must not rebuild or disturb the already-migrated table/events.
    reopened = RotatingSQLiteResearchRunnerIdentityRegistry(path)
    assert reopened.authorize(
        certificate_sha256=fingerprint, spiffe_id=spiffe,
    ) == AuthorizedResearchRunner("owner-a", "runner-idempotent", "key-idempotent")
    assert reopened.verify_identity_audit_chain() == {"valid": True, "event_count": 1}

    import sqlite3
    with sqlite3.connect(path) as db:
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(
                """INSERT INTO research_runner_identities
                (certificate_sha256,spiffe_id,owner_id,runner_id,key_id,active,created_at_unix)
                VALUES (?,?,?,?,?,1,?)""",
                (_sha("second-active-cert"), spiffe, "owner-a", "runner-idempotent", "key-idempotent", 801),
            )
        db.rollback()


def test_concurrent_runner_identity_rotations_have_one_winner(tmp_path):
    path = tmp_path / "runner-identities-rotation-concurrent.sqlite3"
    old_fingerprint = _sha("runner-old-cert-concurrent")
    replacements = [_sha("runner-new-cert-concurrent-a"), _sha("runner-new-cert-concurrent-b")]
    spiffe = "spiffe://yuki.internal/yuki/research-runner/runner-concurrent"
    registry = RotatingSQLiteResearchRunnerIdentityRegistry(path)
    registry.register(
        certificate_sha256=old_fingerprint, spiffe_id=spiffe,
        owner_id="owner-a", runner_id="runner-concurrent", key_id="key-concurrent",
        now_unix=900,
    )

    def rotate(replacement):
        local_registry = RotatingSQLiteResearchRunnerIdentityRegistry(path)
        try:
            local_registry.rotate(
                old_certificate_sha256=old_fingerprint,
                new_certificate_sha256=replacement,
                spiffe_id=spiffe, owner_id="owner-a", runner_id="runner-concurrent",
                key_id="key-concurrent", now_unix=901,
            )
            return "rotated"
        except KeyError:
            return "stale"

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(rotate, replacements))
    assert sorted(outcomes) == ["rotated", "stale"]
    active = [
        fingerprint for fingerprint in [old_fingerprint, *replacements]
        if _is_runner_identity_active(path, fingerprint)
    ]
    assert len(active) == 1
    assert active[0] in replacements
    assert registry.verify_identity_audit_chain() == {"valid": True, "event_count": 3}


def _is_runner_identity_active(path, fingerprint):
    import sqlite3
    with sqlite3.connect(path) as db:
        row = db.execute(
            "SELECT active FROM research_runner_identities WHERE certificate_sha256=?",
            (fingerprint,),
        ).fetchone()
    return row is not None and row[0] == 1
