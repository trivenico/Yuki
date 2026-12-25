"""Regression tests for race-safe, fail-closed desktop profile identity reads."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core.profile_identity import (
    ProfileIdentityError,
    load_or_create_profile_id,
)


class ProfileIdentityTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.path = self.root / "profile_identity.json"

    def _write_identity(self, profile_id="8e7e5db7-86bb-4f5a-a22d-3f8b7a51c2e9", schema_version=1):
        self.path.write_text(
            json.dumps({"schema_version": schema_version, "profile_id": profile_id}),
            encoding="utf-8",
        )

    def test_loads_canonical_profile_identity(self):
        self._write_identity()
        self.assertEqual(
            load_or_create_profile_id(self.root),
            "8e7e5db7-86bb-4f5a-a22d-3f8b7a51c2e9",
        )

    def test_boolean_schema_version_is_not_accepted_as_integer_one(self):
        self._write_identity(schema_version=True)
        with self.assertRaises(ProfileIdentityError):
            load_or_create_profile_id(self.root)
        self.assertTrue(self.path.exists(), "invalid identity must not be replaced")

    def test_hard_linked_profile_identity_is_rejected(self):
        self._write_identity()
        alias = self.root / "identity-alias.json"
        try:
            os.link(self.path, alias)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"hard links are unavailable: {exc}")
        with self.assertRaises(ProfileIdentityError):
            load_or_create_profile_id(self.root)

    def test_identity_replacement_between_lstat_and_open_is_rejected(self):
        self._write_identity()
        outside = self.root / "replacement.json"
        outside.write_text(
            json.dumps({
                "schema_version": 1,
                "profile_id": "e67d21c0-3f08-4c47-a40e-5c2d29f8e64f",
            }),
            encoding="utf-8",
        )
        original_open = os.open
        replaced = False

        def replace_before_open(path, flags, *args, **kwargs):
            nonlocal replaced
            if Path(path) == self.path and not replaced:
                replaced = True
                os.replace(outside, self.path)
            return original_open(path, flags, *args, **kwargs)

        with patch("core.profile_identity.os.open", side_effect=replace_before_open):
            with self.assertRaises(ProfileIdentityError):
                load_or_create_profile_id(self.root)
        self.assertTrue(replaced)
        self.assertEqual(
            json.loads(self.path.read_text(encoding="utf-8"))["profile_id"],
            "e67d21c0-3f08-4c47-a40e-5c2d29f8e64f",
        )

    def test_missing_identity_is_created_once_and_reused(self):
        first = load_or_create_profile_id(self.root)
        second = load_or_create_profile_id(self.root)
        self.assertEqual(first, second)
        self.assertEqual(len(first), 36)


if __name__ == "__main__":
    unittest.main()
