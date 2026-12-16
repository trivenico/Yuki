from __future__ import annotations

import base64

import pytest

pytest.importorskip("cryptography")
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from providers.inference_attestation import InferenceAttestationError
from providers.inference_challenge_store import (
    InferenceChallengeStore,
    verify_and_consume_inference_attestation,
)
from providers.model_manifest import canonical_manifest_bytes


def _signed(challenge, private_key):
    envelope = {
        "schema_version": 1,
        "algorithm": "Ed25519",
        "key_id": "supervisor-key-1",
        "server_id": challenge.server_id,
        "process_generation": challenge.process_generation,
        "candidate_id": challenge.candidate_id,
        "provider_id": challenge.provider_id,
        "model_id": challenge.model_id,
        "manifest_digest": challenge.manifest_digest,
        "loaded_artifact_digest": challenge.artifact_digest,
        "loader_version": "loader-1.0",
        "nonce": challenge.nonce,
        "issued_at": 1000,
        "expires_at": 1045,
    }
    envelope["signature"] = base64.b64encode(
        private_key.sign(canonical_manifest_bytes(envelope))
    ).decode("ascii")
    return envelope


def _keypair():
    private_key = Ed25519PrivateKey.generate()
    public_key = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    return private_key, {"supervisor-key-1": public_key}


def test_signature_is_verified_before_durable_nonce_consumption(tmp_path):
    store = InferenceChallengeStore(tmp_path / "challenges.sqlite3")
    challenge = store.issue(
        server_id="server-a",
        process_generation="generation-1",
        candidate_id="candidate-1",
        provider_id="llama_cpp",
        model_id="model-1",
        manifest_digest="a" * 64,
        artifact_digest="b" * 64,
        now=1000,
    )
    private_key, public_keys = _keypair()
    envelope = _signed(challenge, private_key)
    verified = verify_and_consume_inference_attestation(
        store, challenge, envelope, trusted_public_keys=public_keys, now=1020
    )
    assert verified.server_id == "server-a"
    assert store.pending_count(now=1020) == 0


def test_bad_signature_does_not_consume_challenge(tmp_path):
    store = InferenceChallengeStore(tmp_path / "challenges.sqlite3")
    challenge = store.issue(
        server_id="server-a",
        process_generation="generation-1",
        candidate_id="candidate-1",
        provider_id="llama_cpp",
        model_id="model-1",
        manifest_digest="a" * 64,
        artifact_digest="b" * 64,
        now=1000,
    )
    private_key, public_keys = _keypair()
    envelope = _signed(challenge, private_key)
    envelope["loader_version"] = "tampered"
    with pytest.raises(InferenceAttestationError, match="signature verification failed"):
        verify_and_consume_inference_attestation(
            store, challenge, envelope, trusted_public_keys=public_keys, now=1020
        )
    assert store.pending_count(now=1020) == 1

    valid = _signed(challenge, private_key)
    verify_and_consume_inference_attestation(
        store, challenge, valid, trusted_public_keys=public_keys, now=1020
    )
    assert store.pending_count(now=1020) == 0


def test_verified_challenge_cannot_be_consumed_twice(tmp_path):
    store = InferenceChallengeStore(tmp_path / "challenges.sqlite3")
    challenge = store.issue(
        server_id="server-a",
        process_generation="generation-1",
        candidate_id="candidate-1",
        provider_id="llama_cpp",
        model_id="model-1",
        manifest_digest="a" * 64,
        artifact_digest="b" * 64,
        now=1000,
    )
    private_key, public_keys = _keypair()
    envelope = _signed(challenge, private_key)
    verify_and_consume_inference_attestation(
        store, challenge, envelope, trusted_public_keys=public_keys, now=1020
    )
    with pytest.raises(RuntimeError, match="already consumed"):
        verify_and_consume_inference_attestation(
            store, challenge, envelope, trusted_public_keys=public_keys, now=1020
        )
