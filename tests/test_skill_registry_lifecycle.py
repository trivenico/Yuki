import threading
import unittest
from unittest.mock import Mock

from skills.registry import SkillRegistry


class SkillRegistryLifecycleTests(unittest.TestCase):
    def test_close_releases_owned_skills_in_reverse_registration_order(self):
        calls = []

        class ResourceSkill:
            def __init__(self, name):
                self.name = name
                self.description = name
                self.risk = "low"
            def execute(self, argument=""):
                return None
            def close(self):
                calls.append(self.name)

        registry = SkillRegistry((ResourceSkill("first"), ResourceSkill("second")))
        registry.close()
        self.assertEqual(calls, ["second", "first"])
        self.assertTrue(registry.closed)

    def test_close_is_idempotent(self):
        skill = Mock()
        skill.name = "resource"
        skill.description = "resource"
        skill.risk = "low"
        skill.execute.return_value = None
        registry = SkillRegistry((skill,))
        registry.close()
        registry.close()
        skill.close.assert_called_once_with()

    def test_close_attempts_remaining_resources_after_failure(self):
        calls = []
        class ResourceSkill:
            def __init__(self, name, failures=0):
                self.name, self.description, self.risk = name, name, "low"
                self.failures = failures
            def execute(self, argument=""):
                return None
            def close(self):
                calls.append(self.name)
                if self.failures:
                    self.failures -= 1
                    raise OSError("transient close failure")

        first = ResourceSkill("first")
        flaky = ResourceSkill("second", failures=1)
        registry = SkillRegistry((first, flaky))
        with self.assertRaisesRegex(RuntimeError, "failed to close"):
            registry.close()
        self.assertEqual(calls, ["second", "first"])
        self.assertFalse(registry.closed)
        self.assertIsNone(registry.get("first"))
        registry.close()
        self.assertEqual(calls, ["second", "first", "second"])
        self.assertTrue(registry.closed)

    def test_registration_and_invocation_are_blocked_during_close(self):
        entered_close = threading.Event()
        allow_close = threading.Event()

        class BlockingSkill:
            name = "blocking"
            description = "blocking"
            risk = "low"

            def execute(self, argument=""):
                return "executed"

            def close(self):
                entered_close.set()
                if not allow_close.wait(timeout=5):
                    raise TimeoutError("test did not release close hook")

        registry = SkillRegistry((BlockingSkill(),))
        failures = []

        def close_registry():
            try:
                registry.close()
            except Exception as exc:
                failures.append(exc)

        closer = threading.Thread(target=close_registry)
        closer.start()
        try:
            self.assertTrue(entered_close.wait(timeout=5))
            self.assertIsNone(registry.get("blocking"))
            self.assertEqual(registry.names(), ())
            self.assertEqual(registry.describe(), [])
            self.assertEqual(len(registry), 0)
            with self.assertRaisesRegex(RuntimeError, "shutdown has started"):
                registry.register(BlockingSkill())
        finally:
            allow_close.set()
            closer.join(timeout=5)

        self.assertFalse(closer.is_alive())
        self.assertEqual(failures, [])
        self.assertTrue(registry.closed)

    def test_concurrent_close_calls_do_not_close_a_skill_twice(self):
        entered_close = threading.Event()
        allow_close = threading.Event()
        close_calls = []

        class BlockingSkill:
            name = "blocking"
            description = "blocking"
            risk = "low"

            def execute(self, argument=""):
                return None

            def close(self):
                close_calls.append("close")
                entered_close.set()
                if not allow_close.wait(timeout=5):
                    raise TimeoutError("test did not release close hook")

        registry = SkillRegistry((BlockingSkill(),))
        failures = []

        def close_registry():
            try:
                registry.close()
            except Exception as exc:
                failures.append(exc)

        first = threading.Thread(target=close_registry)
        second = threading.Thread(target=close_registry)
        first.start()
        try:
            self.assertTrue(entered_close.wait(timeout=5))
            second.start()
            self.assertIsNone(registry.get("blocking"))
        finally:
            allow_close.set()
            first.join(timeout=5)
            second.join(timeout=5)

        self.assertFalse(first.is_alive())
        self.assertFalse(second.is_alive())
        self.assertEqual(failures, [])
        self.assertEqual(close_calls, ["close"])
        self.assertTrue(registry.closed)

    def test_close_hook_can_reenter_registry_close_without_deadlocking(self):
        close_calls = []
        registry = None

        class ReentrantSkill:
            name = "reentrant"
            description = "reentrant"
            risk = "low"

            def execute(self, argument=""):
                return None

            def close(self):
                close_calls.append("close")
                registry.close()

        registry = SkillRegistry((ReentrantSkill(),))
        registry.close()
        self.assertEqual(close_calls, ["close"])
        self.assertTrue(registry.closed)

    def test_closed_registry_rejects_new_skills(self):
        registry = SkillRegistry()
        registry.close()
        skill = Mock()
        skill.name = "late"
        with self.assertRaisesRegex(RuntimeError, "closed"):
            registry.register(skill)

    def test_context_manager_closes_registry(self):
        skill = Mock()
        skill.name = "resource"
        skill.description = "resource"
        skill.risk = "low"
        skill.execute.return_value = None
        with SkillRegistry((skill,)) as registry:
            self.assertFalse(registry.closed)
        self.assertTrue(registry.closed)
        skill.close.assert_called_once_with()

    def test_failed_close_is_retryable_without_reclosing_successful_resources(self):
        calls = []
        class ResourceSkill:
            def __init__(self, name, failures=0):
                self.name, self.description, self.risk = name, name, "low"
                self.failures = failures
            def execute(self, argument=""):
                return None
            def close(self):
                calls.append(self.name)
                if self.failures:
                    self.failures -= 1
                    raise OSError("transient close failure")

        first = ResourceSkill("first")
        flaky = ResourceSkill("flaky", failures=1)
        registry = SkillRegistry((first, flaky))
        with self.assertRaises(RuntimeError):
            registry.close()
        self.assertFalse(registry.closed)
        self.assertIsNone(registry.get("first"))
        with self.assertRaisesRegex(RuntimeError, "shutdown has started"):
            registry.register(ResourceSkill("late"))
        registry.close()
        self.assertTrue(registry.closed)
        self.assertEqual(calls, ["flaky", "first", "flaky"])

    def test_closed_registry_does_not_advertise_trusted_builtin_names(self):
        class ResourceSkill:
            name = "builtin"
            description = "builtin"
            risk = "low"
            def execute(self, argument=""):
                return None

        registry = SkillRegistry((ResourceSkill(),))
        self.assertEqual(registry.trusted_builtin_names, frozenset({"builtin"}))
        registry.close()
        self.assertEqual(registry.trusted_builtin_names, frozenset())
        self.assertEqual(registry.trusted_builtin_instances, {})

    def test_registry_length_is_zero_once_shutdown_starts(self):
        class ResourceSkill:
            name = "builtin"
            description = "builtin"
            risk = "low"
            def execute(self, argument=""):
                return None

        registry = SkillRegistry((ResourceSkill(),))
        self.assertEqual(len(registry), 1)
        registry.close()
        self.assertEqual(len(registry), 0)

    def test_closed_registry_does_not_return_skills_for_invocation(self):
        skill = Mock()
        skill.name = "resource"
        skill.description = "resource"
        skill.risk = "low"
        skill.execute.return_value = None
        registry = SkillRegistry((skill,))
        registry.close()
        self.assertIsNone(registry.get("resource"))


    def test_constructor_skills_are_the_implicit_trust_snapshot(self):
        class ResourceSkill:
            def __init__(self, name):
                self.name = name
                self.description = name
                self.risk = "low"
            def execute(self, argument=""):
                return None

        builtin = ResourceSkill("builtin")
        installed_pack = ResourceSkill("installed_pack")
        registry = SkillRegistry((builtin,))
        self.assertEqual(registry.trusted_builtin_names, frozenset({"builtin"}))
        self.assertEqual(registry.trusted_builtin_instances, {"builtin": builtin})

        registry.register(installed_pack)
        self.assertEqual(registry.names(), ("builtin", "installed_pack"))
        self.assertEqual(registry.trusted_builtin_names, frozenset({"builtin"}))
        self.assertEqual(registry.trusted_builtin_instances, {"builtin": builtin})
        registry.close()
        self.assertEqual(registry.trusted_builtin_instances, {})



if __name__ == "__main__":
    unittest.main()
