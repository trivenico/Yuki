import json
import unittest

from knowledge.training_dataset import (
    TrainingDatasetError,
    validate_training_jsonl,
)


def row(record_id="r1", group="g1", **overrides):
    value = {
        "record_id": record_id,
        "category": "planning",
        "leakage_group": group,
        "provenance": "owner_authored",
        "consent_status": "approved",
        "license_id": "owner-authored",
        "license_status": "approved",
        "privacy_classification": "sanitized",
        "redaction_status": "complete",
        "review_status": "approved",
        "messages": [
            {"role": "user", "content": "Plan a safe code review."},
            {"role": "assistant", "content": "Inspect changes, permissions and tests."},
        ],
    }
    value.update(overrides)
    return value


def payload(*rows):
    return b"\n".join(json.dumps(item).encode("utf-8") for item in rows)


class TrainingDatasetTests(unittest.TestCase):
    def test_accepts_eligible_records_and_is_deterministic(self):
        data = payload(row("r2", "shared"), row("r1", "shared"))
        first = validate_training_jsonl(data)
        second = validate_training_jsonl(data)
        self.assertEqual(first, second)
        self.assertEqual(len(first.records), 2)
        self.assertEqual(first.manifest_sha256, second.manifest_sha256)
        self.assertEqual(first.splits[0][1], first.splits[1][1])

    def test_rejects_unknown_or_unapproved_consent_and_provenance(self):
        for overrides in (
            {"consent_status": "unknown"},
            {"consent_status": "pending"},
            {"provenance": "unknown"},
            {"license_id": "unverified"},
            {"license_status": "pending"},
        ):
            with self.subTest(overrides=overrides):
                with self.assertRaises(TrainingDatasetError):
                    validate_training_jsonl(payload(row(**overrides)))

    def test_rejects_unredacted_unreviewed_or_private_records(self):
        for overrides in (
            {"redaction_status": "pending"},
            {"review_status": "pending"},
            {"privacy_classification": "restricted"},
        ):
            with self.subTest(overrides=overrides):
                with self.assertRaises(TrainingDatasetError):
                    validate_training_jsonl(payload(row(**overrides)))

    def test_rejects_unsupported_fields_and_invalid_categories(self):\n        value = row()\n        value["unreviewed_source_note"] = "unknown fields must not be silently discarded"\n        with self.assertRaises(TrainingDatasetError):\n            validate_training_jsonl(payload(value))\n        with self.assertRaises(TrainingDatasetError):\n            validate_training_jsonl(payload(row(category="Security Review")))\n\n    def test_rejects_additional_common_secret_formats(self):\n        for secret in ("github_pat_" + "a" * 32, "sk-" + "b" * 32, "AIza" + "c" * 35):\n            value = row()\n            value["messages"][0]["content"] = "credential: " + secret\n            with self.subTest(secret_type=secret[:8]):\n                with self.assertRaises(TrainingDatasetError):\n                    validate_training_jsonl(payload(value))\n\n    def test_rejects_credentials(self):
        value = row()
        value["messages"][0]["content"] = "Use api_key=sk_live_123456789012"
        with self.assertRaises(TrainingDatasetError):
            validate_training_jsonl(payload(value))

    def test_rejects_duplicate_ids_and_duplicate_json_keys(self):
        with self.assertRaises(TrainingDatasetError):
            validate_training_jsonl(payload(row(), row("r1", "g2")))
        with self.assertRaises(TrainingDatasetError):
            validate_training_jsonl(b'{"record_id":"a","record_id":"b"}')

    def test_rejects_invalid_roles_and_empty_payload(self):
        value = row()
        value["messages"][0]["role"] = "tool"
        with self.assertRaises(TrainingDatasetError):
            validate_training_jsonl(payload(value))
        with self.assertRaises(TrainingDatasetError):
            validate_training_jsonl(b"\n  ")

    def test_metadata_changes_change_manifest_hash(self):
        first = validate_training_jsonl(payload(row()))
        changed = row()
        changed["license_id"] = "CC-BY-4.0"
        second = validate_training_jsonl(payload(changed))
        self.assertNotEqual(first.manifest_sha256, second.manifest_sha256)


if __name__ == "__main__":
    unittest.main()
