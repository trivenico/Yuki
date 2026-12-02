import unittest
from unittest.mock import patch

from core.resource_profile import build_resource_profile, detect_total_memory_bytes


_GIB = 1024 ** 3


class ResourceProfileTests(unittest.TestCase):
    def test_512_mb_uses_model_free_micro_profile(self):
        profile = build_resource_profile(512 * 1024 ** 2)
        self.assertEqual(profile.name, "micro")
        self.assertFalse(profile.model_loading_allowed)
        self.assertEqual(profile.recommended_model_memory_bytes, 0)
        self.assertEqual(profile.max_concurrent_tasks, 1)
        self.assertFalse(profile.voice_recommended)

    def test_lite_profile_only_recommends_tiny_model_budget(self):
        profile = build_resource_profile(2 * _GIB)
        self.assertEqual(profile.name, "lite")
        self.assertTrue(profile.model_loading_allowed)
        self.assertLess(profile.recommended_model_memory_bytes, _GIB)
        self.assertEqual(profile.max_context_tokens, 1024)

    def test_standard_and_workstation_profiles_are_bounded(self):
        standard = build_resource_profile(8 * _GIB)
        workstation = build_resource_profile(32 * _GIB)
        self.assertEqual(standard.name, "standard")
        self.assertEqual(standard.max_concurrent_tasks, 2)
        self.assertEqual(workstation.name, "workstation")
        self.assertEqual(workstation.max_concurrent_tasks, 4)

    def test_unknown_memory_fails_closed_for_model_loading(self):
        profile = build_resource_profile(None)
        with patch("core.resource_profile.detect_total_memory_bytes", return_value=None):
            profile = build_resource_profile()
        self.assertEqual(profile.name, "unknown")
        self.assertFalse(profile.model_loading_allowed)
        self.assertIsNone(profile.total_memory_bytes)

    def test_invalid_memory_values_are_rejected(self):
        for value in (0, -1, True, 1.5, "512MB"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                build_resource_profile(value)

    def test_profile_serializes_for_doctor_output(self):
        payload = build_resource_profile(512 * 1024 ** 2).to_dict()
        self.assertEqual(payload["name"], "micro")
        self.assertIn("total_memory_bytes", payload)
        self.assertIn("detection", payload)

    def test_memory_detection_returns_positive_value_or_none(self):
        value = detect_total_memory_bytes()
        self.assertTrue(value is None or (type(value) is int and value > 0))


if __name__ == "__main__":
    unittest.main()
