import hashlib
import os
import tempfile
import unittest
from pathlib import Path

from evaluation.artifact_verifier import ArtifactVerificationError, FileArtifactVerifier
from evaluation.candidate_registry import EvaluationCandidate


class FileArtifactVerifierTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / "artifacts"
        self.root.mkdir()
        self.artifact = self.root / "model.bin"
        self.payload = b"immutable-model-artifact" * 100
        self.artifact.write_bytes(self.payload)
        self.candidate = EvaluationCandidate(
            "owner-a", "candidate-v1", "local", "model",
            hashlib.sha256(self.payload).hexdigest(),
            "2026-12-16T00:00:00+00:00",
        )

    def tearDown(self):
        self.temp.cleanup()

    def verifier(self, path="model.bin", **kwargs):
        return FileArtifactVerifier(self.root, lambda candidate: path, **kwargs)

    def test_verifies_exact_file_bytes_with_bounded_streaming(self):
        verifier = self.verifier(chunk_bytes=4096)
        self.assertIs(verifier(self.candidate), True)

    def test_digest_mismatch_returns_false(self):
        wrong = EvaluationCandidate(
            self.candidate.owner_id, self.candidate.candidate_id,
            self.candidate.provider_id, self.candidate.model_id,
            "0" * 64, self.candidate.registered_at,
        )
        self.assertIs(self.verifier()(wrong), False)

    def test_path_escape_is_rejected(self):
        outside = Path(self.temp.name) / "outside.bin"
        outside.write_bytes(self.payload)
        with self.assertRaises(ArtifactVerificationError):
            self.verifier("../outside.bin")(self.candidate)

    def test_symlink_is_rejected(self):
        link = self.root / "linked.bin"
        try:
            link.symlink_to(self.artifact)
        except (OSError, NotImplementedError):
            self.skipTest("symlink creation is unavailable on this platform")
        with self.assertRaises(ArtifactVerificationError):
            self.verifier("linked.bin")(self.candidate)

    def test_directory_and_empty_file_are_rejected(self):
        with self.assertRaises(ArtifactVerificationError):
            self.verifier(".")(self.candidate)
        empty = self.root / "empty.bin"
        empty.touch()
        with self.assertRaises(ArtifactVerificationError):
            self.verifier("empty.bin")(self.candidate)

    def test_size_limit_is_enforced(self):
        with self.assertRaises(ArtifactVerificationError):
            self.verifier(max_bytes=10)(self.candidate)

    def test_resolver_must_return_a_path(self):
        verifier = FileArtifactVerifier(self.root, lambda candidate: None)
        with self.assertRaises(ArtifactVerificationError):
            verifier(self.candidate)

    def test_root_must_not_be_a_symlink(self):
        link = Path(self.temp.name) / "root-link"
        try:
            link.symlink_to(self.root, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("symlink creation is unavailable on this platform")
        with self.assertRaises(ArtifactVerificationError):
            FileArtifactVerifier(link, lambda candidate: "model.bin")


if __name__ == "__main__":
    unittest.main()
