import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

from companion.memory import MemoryConsentStore
from core.owner_memory_service import OwnerMemoryService


class FakeCoordinator:
    def __init__(self):
        self.events = []

    def acquire(self, owner, purpose, *, ttl_seconds):
        lease = (owner, purpose, len(self.events))
        self.events.append(("acquire", owner, purpose))
        return lease

    @contextmanager
    def protect(self, lease):
        self.events.append(("enter", lease[1]))
        try:
            yield
        finally:
            self.events.append(("exit", lease[1]))

    def release(self, lease):
        self.events.append(("release", lease[1]))
        return True

    def acquire_context_use(self, owner, *, ttl_seconds):
        lease = {"owner_id": owner, "lease_id": "ctx-1", "generation": 4}
        self.events.append(("context_acquire", owner))
        return lease

    def renew_context_use(self, lease, *, ttl_seconds):
        self.events.append(("context_renew", lease["lease_id"]))
        return lease

    def release_context_use(self, lease):
        self.events.append(("context_release", lease["lease_id"]))
        return True


class FakeStore:
    def add(self, text, *, category="note"):
        return {"text": text, "category": category}

    def list(self, limit=50):
        return [{"text": "saved"}][:limit]

    def update(self, memory_id, text, **kwargs):
        return {"id": memory_id, "text": text}

    def delete(self, memory_id):
        return True

    def clear(self):
        return 1

    def context_entries(self, *, query, limit=10):
        return [{"id": "m1", "text": "saved"}][:limit]

    def contradiction_candidates(self, *, min_overlap=0.5, limit=100):
        return []


class OwnerMemoryOperationFenceTests(unittest.TestCase):
    def test_owner_crud_is_inside_protected_transaction(self):
        with tempfile.TemporaryDirectory() as directory:
            consent = MemoryConsentStore(Path(directory) / "consent.json")
            coordinator = FakeCoordinator()
            service = OwnerMemoryService(
                Path(directory) / "owners", consent,
                operation_coordinator=coordinator,
            )
            service._store = lambda owner: FakeStore()
            result = service.remember(SimpleNamespace(user_id="owner-1"), "hello")
            self.assertEqual(result["text"], "hello")
            self.assertEqual(
                [event[0] for event in coordinator.events],
                ["acquire", "enter", "exit", "release"],
            )
            self.assertEqual(coordinator.events[0][2], "memory.write")

    def test_context_snapshot_reads_consent_entries_and_conflicts_under_one_lease(self):
        with tempfile.TemporaryDirectory() as directory:
            consent = MemoryConsentStore(Path(directory) / "consent.json")
            consent.set_enabled("owner-1", True)
            coordinator = FakeCoordinator()
            service = OwnerMemoryService(
                Path(directory) / "owners", consent,
                operation_coordinator=coordinator,
            )
            service._store = lambda owner: FakeStore()
            snapshot = service.context_for_owner("owner-1").context_snapshot(query="saved")
            self.assertTrue(snapshot["enabled"])
            self.assertEqual(snapshot["entries"][0]["text"], "saved")
            self.assertEqual(snapshot["conflicts"], [])
            self.assertEqual(
                [event[0] for event in coordinator.events],
                ["acquire", "enter", "exit", "release"],
            )
            self.assertEqual(coordinator.events[0][2], "memory.context.snapshot")

    def test_context_use_scope_holds_and_releases_renewable_lease(self):
        with tempfile.TemporaryDirectory() as directory:
            consent = MemoryConsentStore(Path(directory) / "consent.json")
            coordinator = FakeCoordinator()
            service = OwnerMemoryService(
                Path(directory) / "owners", consent,
                operation_coordinator=coordinator,
            )
            adapter = service.context_for_owner("owner-1")
            with adapter.context_use_scope(ttl_seconds=2, renew_interval_seconds=0.05) as lost:
                self.assertFalse(lost.is_set())
            self.assertIn(("context_acquire", "owner-1"), coordinator.events)
            self.assertIn(("context_release", "ctx-1"), coordinator.events)

    def test_context_use_scope_rejects_invalid_ttl_values_before_acquiring(self):
        invalid_ttls = (True, False, 0, -1, 3601, float("nan"), float("inf"), "2")
        with tempfile.TemporaryDirectory() as directory:
            consent = MemoryConsentStore(Path(directory) / "consent.json")
            coordinator = FakeCoordinator()
            service = OwnerMemoryService(
                Path(directory) / "owners", consent,
                operation_coordinator=coordinator,
            )
            for ttl in invalid_ttls:
                with self.subTest(ttl=ttl):
                    with self.assertRaises(ValueError):
                        with service.context_use_scope(
                            "owner-1", ttl_seconds=ttl, renew_interval_seconds=0.1
                        ):
                            self.fail("invalid lease TTL must not enter the scope")
            self.assertFalse(any(event[0] == "context_acquire" for event in coordinator.events))

    def test_context_use_scope_rejects_invalid_renewal_intervals_before_acquiring(self):
        invalid_intervals = (True, False, 0, -0.1, 180, float("nan"), float("inf"), "1")
        with tempfile.TemporaryDirectory() as directory:
            consent = MemoryConsentStore(Path(directory) / "consent.json")
            coordinator = FakeCoordinator()
            service = OwnerMemoryService(
                Path(directory) / "owners", consent,
                operation_coordinator=coordinator,
            )
            for interval in invalid_intervals:
                with self.subTest(interval=interval):
                    with self.assertRaises(ValueError):
                        with service.context_use_scope(
                            "owner-1", ttl_seconds=180, renew_interval_seconds=interval
                        ):
                            self.fail("invalid renewal interval must not enter the scope")
            self.assertFalse(any(event[0] == "context_acquire" for event in coordinator.events))

    def test_context_scope_renews_and_signals_lease_loss(self):
        class LosingCoordinator(FakeCoordinator):
            def renew_context_use(self, lease, *, ttl_seconds):
                self.events.append(("context_renew", lease["lease_id"]))
                raise RuntimeError("coordinator_unavailable")

        with tempfile.TemporaryDirectory() as directory:
            consent = MemoryConsentStore(Path(directory) / "consent.json")
            coordinator = LosingCoordinator()
            service = OwnerMemoryService(
                Path(directory) / "owners", consent,
                operation_coordinator=coordinator,
            )
            adapter = service.context_for_owner("owner-1")
            with adapter.context_use_scope(ttl_seconds=1, renew_interval_seconds=0.02) as lost:
                self.assertTrue(lost.wait(1))
            self.assertIn(("context_release", "ctx-1"), coordinator.events)

    def test_consent_change_requires_serialized_context_drain(self):
        class TransitionCoordinator(FakeCoordinator):
            def __init__(self):
                super().__init__()
                self.gate = "open"
                self.drained = False
            @contextmanager
            def context_transition_lock(self, owner):
                self.events.append(("transition_lock", owner))
                yield
            def begin_context_drain(self, owner):
                self.gate = "draining"
                self.events.append(("drain", owner))
                return {"owner_id": owner, "generation": 5, "status": "draining"}
            def wait_for_context_drain(self, drain, *, timeout_seconds):
                self.assertion = self.gate == "draining"
                self.events.append(("wait", drain["generation"]))
                self.drained = True
            def reopen_context_gate(self, drain):
                if not self.drained:
                    raise AssertionError("cannot reopen before drain")
                self.gate = "open"
                self.events.append(("reopen", drain["generation"]))

        with tempfile.TemporaryDirectory() as directory:
            consent = MemoryConsentStore(Path(directory) / "consent.json")
            coordinator = TransitionCoordinator()
            service = OwnerMemoryService(
                Path(directory) / "owners", consent,
                operation_coordinator=coordinator,
            )
            result = service.set_enabled(SimpleNamespace(user_id="owner-1"), False)
            self.assertEqual(result, {"enabled": False})
            self.assertFalse(consent.is_enabled("owner-1"))
            self.assertEqual(
                [event[0] for event in coordinator.events],
                ["transition_lock", "drain", "wait", "reopen"],
            )
            self.assertEqual(coordinator.gate, "open")

    def test_consent_persistence_failure_leaves_context_gate_draining(self):
        class FailingConsent:
            def is_enabled(self, owner):
                return True
            def set_enabled(self, owner, enabled):
                raise OSError("disk unavailable")

        class TransitionCoordinator(FakeCoordinator):
            def __init__(self):
                super().__init__()
                self.gate = "open"
            @contextmanager
            def context_transition_lock(self, owner):
                yield
            def begin_context_drain(self, owner):
                self.gate = "draining"
                return {"owner_id": owner, "generation": 5, "status": "draining"}
            def wait_for_context_drain(self, drain, *, timeout_seconds):
                return None
            def reopen_context_gate(self, drain):
                self.gate = "open"

        coordinator = TransitionCoordinator()
        with tempfile.TemporaryDirectory() as directory:
            service = OwnerMemoryService(
                Path(directory) / "owners", FailingConsent(),
                operation_coordinator=coordinator,
            )
            with self.assertRaises(OSError):
                service.set_enabled(SimpleNamespace(user_id="owner-1"), False)
        self.assertEqual(coordinator.gate, "draining")

    def test_recovery_reopens_drained_gate_from_persisted_consent(self):
        class TransitionCoordinator(FakeCoordinator):
            def __init__(self):
                super().__init__()
                self.gate = "draining"
                self.generation = 8
            @contextmanager
            def context_transition_lock(self, owner):
                self.events.append(("transition_lock", owner))
                yield
            def begin_context_drain(self, owner):
                self.events.append(("resume_drain", owner))
                return {"owner_id": owner, "generation": self.generation, "status": "draining"}
            def wait_for_context_drain(self, drain, *, timeout_seconds):
                self.events.append(("recovery_wait", drain["generation"]))
            def reopen_context_gate(self, drain):
                self.gate = "open"
                self.events.append(("recovery_reopen", drain["generation"]))

        with tempfile.TemporaryDirectory() as directory:
            consent = MemoryConsentStore(Path(directory) / "consent.json")
            consent.set_enabled("owner-1", False)
            coordinator = TransitionCoordinator()
            service = OwnerMemoryService(
                Path(directory) / "owners", consent,
                operation_coordinator=coordinator,
            )
            result = service.recover_context_admission(SimpleNamespace(user_id="owner-1"))
            self.assertEqual(result, {"enabled": False})
            self.assertEqual(coordinator.gate, "open")
            self.assertEqual(
                [event[0] for event in coordinator.events],
                ["transition_lock", "resume_drain", "recovery_wait", "recovery_reopen"],
            )

    def test_recovery_fails_closed_when_persisted_consent_is_invalid(self):
        class InvalidConsent:
            def is_enabled(self, owner):
                return "false"
            def set_enabled(self, owner, enabled):
                raise AssertionError("recovery must not write consent")

        class TransitionCoordinator(FakeCoordinator):
            def __init__(self):
                super().__init__()
                self.gate = "draining"
            @contextmanager
            def context_transition_lock(self, owner):
                yield
            def begin_context_drain(self, owner):
                return {"owner_id": owner, "generation": 9, "status": "draining"}
            def wait_for_context_drain(self, drain, *, timeout_seconds):
                return None
            def reopen_context_gate(self, drain):
                self.gate = "open"

        coordinator = TransitionCoordinator()
        with tempfile.TemporaryDirectory() as directory:
            service = OwnerMemoryService(
                Path(directory) / "owners", InvalidConsent(),
                operation_coordinator=coordinator,
            )
            with self.assertRaisesRegex(RuntimeError, "memory_consent_state_invalid"):
                service.recover_context_admission(SimpleNamespace(user_id="owner-1"))
        self.assertEqual(coordinator.gate, "draining")

    def test_context_adapter_rechecks_consent_inside_each_protected_read(self):
        with tempfile.TemporaryDirectory() as directory:
            consent = MemoryConsentStore(Path(directory) / "consent.json")
            coordinator = FakeCoordinator()
            service = OwnerMemoryService(
                Path(directory) / "owners", consent,
                operation_coordinator=coordinator,
            )
            service._store = lambda owner: FakeStore()
            adapter = service.context_for_owner("owner-1")
            self.assertFalse(adapter.context_enabled)
            self.assertEqual(adapter.context_entries(query="saved"), [])
            consent.set_enabled("owner-1", True)
            self.assertTrue(adapter.context_enabled)
            self.assertEqual(adapter.context_entries(query="saved")[0]["text"], "saved")
            consent.set_enabled("owner-1", False)
            self.assertEqual(adapter.context_entries(query="saved"), [])
            self.assertTrue(any(event[0] == "enter" and event[1] == "memory.context.read"
                                for event in coordinator.events))


    def test_context_scope_rejects_integer_values_that_overflow_float_conversion(self):
        oversized = 10 ** 10000
        with tempfile.TemporaryDirectory() as directory:
            consent = MemoryConsentStore(Path(directory) / "consent.json")
            coordinator = FakeCoordinator()
            service = OwnerMemoryService(
                Path(directory) / "owners", consent,
                operation_coordinator=coordinator,
            )
            for kwargs in (
                {"ttl_seconds": oversized, "renew_interval_seconds": 0.1},
                {"ttl_seconds": 2, "renew_interval_seconds": oversized},
            ):
                with self.subTest(kwargs=tuple(kwargs)):
                    with self.assertRaises(ValueError):
                        with service.context_use_scope("owner-1", **kwargs):
                            self.fail("oversized numeric values must be rejected")
            self.assertFalse(any(event[0] == "context_acquire" for event in coordinator.events))

    def test_recovery_rejects_oversized_timeout_before_lock_or_drain(self):
        class TransitionCoordinator(FakeCoordinator):
            def context_transition_lock(self, owner):
                raise AssertionError("invalid timeout must fail before lock acquisition")

        with tempfile.TemporaryDirectory() as directory:
            service = OwnerMemoryService(
                Path(directory) / "owners",
                MemoryConsentStore(Path(directory) / "consent.json"),
                operation_coordinator=TransitionCoordinator(),
            )
            with self.assertRaises(ValueError):
                service.recover_context_admission(
                    SimpleNamespace(user_id="owner-1"), timeout_seconds=10 ** 10000,
                )

    def test_recovery_drain_timeout_never_reopens_gate(self):
        class TransitionCoordinator(FakeCoordinator):
            def __init__(self):
                super().__init__()
                self.reopened = False
            @contextmanager
            def context_transition_lock(self, owner):
                yield
            def begin_context_drain(self, owner):
                return {"owner_id": owner, "generation": 11, "status": "draining"}
            def wait_for_context_drain(self, drain, *, timeout_seconds):
                raise TimeoutError("drain did not finish")
            def reopen_context_gate(self, drain):
                self.reopened = True

        coordinator = TransitionCoordinator()
        with tempfile.TemporaryDirectory() as directory:
            service = OwnerMemoryService(
                Path(directory) / "owners",
                MemoryConsentStore(Path(directory) / "consent.json"),
                operation_coordinator=coordinator,
            )
            with self.assertRaisesRegex(TimeoutError, "drain did not finish"):
                service.recover_context_admission(SimpleNamespace(user_id="owner-1"))
        self.assertFalse(coordinator.reopened)

    def test_recovery_consent_read_failure_never_reopens_gate(self):
        class UnreadableConsent:
            def is_enabled(self, owner):
                raise OSError("consent store unavailable")
            def set_enabled(self, owner, enabled):
                raise AssertionError("recovery must not mutate consent")

        class TransitionCoordinator(FakeCoordinator):
            def __init__(self):
                super().__init__()
                self.reopened = False
            @contextmanager
            def context_transition_lock(self, owner):
                yield
            def begin_context_drain(self, owner):
                return {"owner_id": owner, "generation": 12, "status": "draining"}
            def wait_for_context_drain(self, drain, *, timeout_seconds):
                return None
            def reopen_context_gate(self, drain):
                self.reopened = True

        coordinator = TransitionCoordinator()
        with tempfile.TemporaryDirectory() as directory:
            service = OwnerMemoryService(
                Path(directory) / "owners", UnreadableConsent(),
                operation_coordinator=coordinator,
            )
            with self.assertRaisesRegex(OSError, "consent store unavailable"):
                service.recover_context_admission(SimpleNamespace(user_id="owner-1"))
        self.assertFalse(coordinator.reopened)


    def test_postgres_style_atomic_transition_persists_and_reopens_together(self):
        class AtomicCoordinator(FakeCoordinator):
            def __init__(self):
                super().__init__()
                self.committed = None
            @contextmanager
            def context_transition_lock(self, owner):
                yield
            def begin_context_drain(self, owner):
                self.events.append(("drain", owner))
                return {"owner_id": owner, "generation": 21, "status": "draining"}
            def wait_for_context_drain(self, drain, *, timeout_seconds):
                self.events.append(("wait", drain["generation"]))
            def commit_memory_context_transition(self, drain, enabled):
                self.events.append(("atomic_commit", drain["generation"], enabled))
                self.committed = enabled

        class NoWriteConsent:
            def is_enabled(self, owner):
                return False
            def set_enabled(self, owner, enabled):
                raise AssertionError("atomic coordinator path must not write legacy consent")

        coordinator = AtomicCoordinator()
        with tempfile.TemporaryDirectory() as directory:
            service = OwnerMemoryService(
                Path(directory) / "owners", NoWriteConsent(),
                operation_coordinator=coordinator,
            )
            result = service.set_enabled(SimpleNamespace(user_id="owner-1"), True)
        self.assertEqual(result, {"enabled": True})
        self.assertTrue(coordinator.committed)
        self.assertEqual([event[0] for event in coordinator.events],
                         ["drain", "wait", "atomic_commit"])


if __name__ == "__main__":
    unittest.main()
