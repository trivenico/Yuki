import unittest

from core.resource_lifecycle import ResourceLifecycle, ResourceShutdownError, rollback_resources


class _Resource:
    def __init__(self, name, events, fail=0):
        self.name = name
        self.events = events
        self.fail = fail

    def close(self):
        self.events.append(self.name)
        if self.fail:
            self.fail -= 1
            raise OSError("temporary close failure")


class ResourceLifecycleTests(unittest.TestCase):
    def test_reverse_order_deduplication_and_idempotence(self):
        events = []
        first = _Resource("first", events)
        second = _Resource("second", events)
        lifecycle = ResourceLifecycle((first, second, first))
        lifecycle.close()
        lifecycle.close()
        self.assertEqual(events, ["first", "second"])
        self.assertTrue(lifecycle.closed)

    def test_continues_after_failure_and_retries_only_failed_resource(self):
        events = []
        stable = _Resource("stable", events)
        retry = _Resource("retry", events, fail=1)
        lifecycle = ResourceLifecycle((stable, retry))
        with self.assertRaises(ResourceShutdownError):
            lifecycle.close()
        self.assertFalse(lifecycle.closed)
        lifecycle.close()
        self.assertTrue(lifecycle.closed)
        self.assertEqual(events, ["retry", "stable", "retry"])

    def test_stop_on_error_retains_borrowed_dependencies_until_retry(self):
        events = []
        provider = _Resource("provider", events)
        borrower = _Resource("borrower", events, fail=1)
        lifecycle = ResourceLifecycle((provider, borrower), stop_on_error=True)
        with self.assertRaises(ResourceShutdownError):
            lifecycle.close()
        self.assertEqual(events, ["borrower"])
        self.assertFalse(lifecycle.closed)
        lifecycle.close()
        self.assertEqual(events, ["borrower", "borrower", "provider"])
        self.assertTrue(lifecycle.closed)

    def test_startup_rollback_can_preserve_borrowed_dependencies(self):
        events = []
        provider = _Resource("provider", events)
        borrower = _Resource("borrower", events, fail=1)
        original = RuntimeError("startup failed")
        lifecycle = rollback_resources(
            original, (provider, borrower), stop_on_error=True,
        )
        self.assertFalse(lifecycle.closed)
        self.assertIs(original.yuki_cleanup_lifecycle, lifecycle)
        self.assertEqual(events, ["borrower"])
        lifecycle.close()
        self.assertEqual(events, ["borrower", "borrower", "provider"])
        self.assertTrue(lifecycle.closed)

    def test_prerequisite_failure_keeps_all_resources_open(self):
        events = []
        resource = _Resource("resource", events)
        lifecycle = ResourceLifecycle((resource,))

        def fail():
            raise PermissionError("revocation failed")

        with self.assertRaises(ResourceShutdownError):
            lifecycle.close(before_close=fail)
        self.assertEqual(events, [])
        lifecycle.close(before_close=lambda: events.append("prerequisite"))
        self.assertEqual(events, ["prerequisite", "resource"])
        self.assertTrue(lifecycle.closed)


    def test_startup_rollback_preserves_failed_resource_for_retry(self):
        events = []
        resource = _Resource("resource", events, fail=1)
        original = RuntimeError("startup failed")
        lifecycle = rollback_resources(original, (resource,))
        self.assertFalse(lifecycle.closed)
        self.assertIs(original.yuki_cleanup_lifecycle, lifecycle)
        self.assertEqual(events, ["resource"])
        lifecycle.close()
        self.assertTrue(lifecycle.closed)
        self.assertEqual(events, ["resource", "resource"])


if __name__ == "__main__":
    unittest.main()
