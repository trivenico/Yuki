import tempfile
import unittest
from pathlib import Path
from threading import Event, Thread

from automation.agent_plan_monitor_supervisor import (
    AgentPlanMonitorSupervisor,
    MonitoredPlan,
)
from automation.agent_plan_monitor_subscriptions import AgentPlanMonitorSubscriptionStore


class FakeMonitor:
    def __init__(self, *, fail_plan=None, on_poll=None):
        self.calls = []
        self.fail_plan = fail_plan
        self.on_poll = on_poll

    def poll(self, *, owner_id, plan_id):
        self.calls.append((owner_id, plan_id))
        if self.on_poll is not None:
            self.on_poll()
        if plan_id == self.fail_plan:
            raise PermissionError("not authorized")


class AgentPlanMonitorSupervisorTests(unittest.TestCase):
    def test_cycle_uses_only_explicit_bounded_registry_entries(self):
        monitor = FakeMonitor()
        supervisor = AgentPlanMonitorSupervisor(
            monitor,
            lambda: [MonitoredPlan("owner-a", "plan-1"), MonitoredPlan("owner-b", "plan-2")],
            max_plans_per_cycle=2,
        )
        report = supervisor.run_cycle()
        self.assertEqual(report.plans_seen, 2)
        self.assertEqual(report.plans_polled, 2)
        self.assertEqual(report.failures, ())
        self.assertEqual(monitor.calls, [("owner-a", "plan-1"), ("owner-b", "plan-2")])

    def test_supervisor_consumes_owner_consented_durable_registry(self):
        with tempfile.TemporaryDirectory() as temp:
            store = AgentPlanMonitorSubscriptionStore(
                Path(temp) / "subscriptions.sqlite3",
                authorize_owner=lambda owner, action, plan: (
                    owner == "owner" and action == "agent:lifecycle:subscribe"
                ),
                authorize_service=lambda actor, action: (
                    actor == "monitor-service"
                    and action == "agent:lifecycle:subscriptions:read"
                ),
            )
            store.subscribe(owner_id="owner", plan_id="plan-1")
            monitor = FakeMonitor()
            supervisor = AgentPlanMonitorSupervisor(
                monitor,
                lambda: store.list_for_monitor(service_actor_id="monitor-service"),
            )
            report = supervisor.run_cycle()
            self.assertEqual(report.plans_polled, 1)
            self.assertEqual(monitor.calls, [("owner", "plan-1")])

    def test_poll_failure_is_isolated_and_sanitized(self):
        monitor = FakeMonitor(fail_plan="plan-b")
        supervisor = AgentPlanMonitorSupervisor(
            monitor,
            lambda: [MonitoredPlan("owner", "plan-a"), MonitoredPlan("owner", "plan-b")],
        )
        report = supervisor.run_cycle()
        self.assertEqual(report.plans_polled, 1)
        self.assertEqual(len(report.failures), 1)
        self.assertEqual(report.failures[0].error_type, "PermissionError")
        self.assertNotIn("not authorized", repr(report.failures))

    def test_registry_must_be_bounded_valid_and_unique(self):
        monitor = FakeMonitor()
        too_many = AgentPlanMonitorSupervisor(
            monitor, lambda: [MonitoredPlan("owner", f"p-{i}") for i in range(2)],
            max_plans_per_cycle=1,
        )
        with self.assertRaises(ValueError):
            too_many.run_cycle()
        duplicate = AgentPlanMonitorSupervisor(
            monitor, lambda: [MonitoredPlan("owner", "p"), MonitoredPlan("owner", "p")],
        )
        with self.assertRaises(ValueError):
            duplicate.run_cycle()
        invalid = AgentPlanMonitorSupervisor(monitor, lambda: [("owner", "p")])
        with self.assertRaises(TypeError):
            invalid.run_cycle()

    def test_shutdown_stops_after_current_poll(self):
        entered = Event()
        release = Event()

        def block():
            entered.set()
            release.wait(timeout=5)

        monitor = FakeMonitor(on_poll=block)
        supervisor = AgentPlanMonitorSupervisor(
            monitor,
            lambda: [MonitoredPlan("owner", "p1"), MonitoredPlan("owner", "p2")],
            poll_interval_seconds=0.1,
        )
        thread = Thread(target=supervisor.run_until_shutdown)
        thread.start()
        self.assertTrue(entered.wait(timeout=2))
        supervisor.request_shutdown()
        release.set()
        thread.join(timeout=3)
        self.assertFalse(thread.is_alive())
        self.assertEqual(monitor.calls, [("owner", "p1")])
        self.assertEqual(supervisor.health_snapshot()["lifecycle_state"], "closed")
        self.assertEqual(supervisor.health_snapshot()["health_state"], "stopped")

    def test_service_loop_recovers_from_transient_registry_failure(self):
        recovered = Event()
        calls = {"count": 0}

        def registry():
            calls["count"] += 1
            if calls["count"] == 1:
                raise RuntimeError("temporary registry outage")
            recovered.set()
            return []

        supervisor = AgentPlanMonitorSupervisor(
            FakeMonitor(), registry, poll_interval_seconds=0.1,
        )
        thread = Thread(target=supervisor.run_until_shutdown)
        thread.start()
        self.assertTrue(recovered.wait(timeout=3))
        supervisor.request_shutdown()
        thread.join(timeout=3)
        self.assertFalse(thread.is_alive())
        self.assertGreaterEqual(calls["count"], 2)
        self.assertEqual(supervisor.health_snapshot()["lifecycle_state"], "closed")

    def test_registry_failure_fails_cycle_closed(self):
        monitor = FakeMonitor()
        supervisor = AgentPlanMonitorSupervisor(
            monitor, lambda: (_ for _ in ()).throw(RuntimeError("registry unavailable")),
        )
        with self.assertRaises(RuntimeError):
            supervisor.run_cycle()
        self.assertEqual(monitor.calls, [])
        self.assertEqual(supervisor.health_snapshot()["health_state"], "degraded")
        self.assertEqual(supervisor.health_snapshot()["last_error_type"], "RuntimeError")

    def test_configuration_is_bounded(self):
        monitor = FakeMonitor()
        with self.assertRaises(ValueError):
            AgentPlanMonitorSupervisor(monitor, lambda: [], poll_interval_seconds=0)
        with self.assertRaises(ValueError):
            AgentPlanMonitorSupervisor(monitor, lambda: [], max_plans_per_cycle=1001)
        with self.assertRaises(TypeError):
            AgentPlanMonitorSupervisor(object(), lambda: [])

    def test_metrics_and_observer_are_aggregate_and_fail_closed_independently(self):
        events = []
        def observe(event):
            events.append(event)
            if event.event_type == "plan_failed":
                raise RuntimeError("telemetry unavailable")

        monitor = FakeMonitor(fail_plan="plan-b")
        supervisor = AgentPlanMonitorSupervisor(
            monitor,
            lambda: [MonitoredPlan("sensitive-owner", "plan-a"),
                     MonitoredPlan("sensitive-owner", "plan-b")],
            observe=observe,
        )
        report = supervisor.run_cycle()
        self.assertEqual(report.plans_seen, 2)
        self.assertEqual(report.plans_polled, 1)
        snapshot = supervisor.health_snapshot()
        self.assertEqual(snapshot["cycles_started_total"], 1)
        self.assertEqual(snapshot["cycles_failed_total"], 1)
        self.assertEqual(snapshot["plans_seen_total"], 2)
        self.assertEqual(snapshot["plans_polled_total"], 1)
        self.assertEqual(snapshot["plan_failures_total"], 1)
        self.assertEqual(snapshot["observer_failures_total"], 1)
        self.assertGreaterEqual(snapshot["last_cycle_duration_seconds"], 0)
        self.assertEqual([event.event_type for event in events],
                         ["cycle_started", "plan_failed", "cycle_completed"])
        for event in events:
            self.assertFalse(hasattr(event, "owner_id"))
            self.assertFalse(hasattr(event, "plan_id"))


    def test_bounded_exponential_backoff_caps_after_repeated_failures(self):
        supervisor = AgentPlanMonitorSupervisor(
            FakeMonitor(),
            lambda: (_ for _ in ()).throw(RuntimeError("registry outage")),
            poll_interval_seconds=0.1,
            max_backoff_seconds=0.25,
        )
        for expected in (0.1, 0.2, 0.25, 0.25):
            with self.assertRaises(RuntimeError):
                supervisor.run_cycle()
            self.assertAlmostEqual(supervisor.health_snapshot()["current_backoff_seconds"], expected, places=2)
        self.assertEqual(supervisor.max_backoff_seconds, 0.25)

    def test_backoff_configuration_must_be_bounded_and_not_below_poll_interval(self):
        with self.assertRaises(ValueError):
            AgentPlanMonitorSupervisor(
                FakeMonitor(), lambda: [], poll_interval_seconds=1,
                max_backoff_seconds=0.5,
            )
        with self.assertRaises(ValueError):
            AgentPlanMonitorSupervisor(
                FakeMonitor(), lambda: [], poll_interval_seconds=1,
                max_backoff_seconds=3601,
            )

    def test_readiness_requires_a_successful_cycle_while_service_is_running(self):
        completed = Event()
        def observe(event):
            if event.event_type == "cycle_completed":
                completed.set()

        supervisor = AgentPlanMonitorSupervisor(
            FakeMonitor(), lambda: [], poll_interval_seconds=0.1, observe=observe,
        )
        self.assertEqual(supervisor.health_snapshot()["readiness_state"], "not_ready")
        thread = Thread(target=supervisor.run_until_shutdown)
        thread.start()
        self.assertTrue(completed.wait(timeout=2))
        self.assertEqual(supervisor.health_snapshot()["readiness_state"], "ready")
        supervisor.request_shutdown()
        thread.join(timeout=3)
        self.assertFalse(thread.is_alive())
        self.assertEqual(supervisor.health_snapshot()["readiness_state"], "not_ready")


    def test_supervisor_instance_is_single_use_and_restart_uses_fresh_instance(self):
        first_cycle = Event()
        first = AgentPlanMonitorSupervisor(
            FakeMonitor(),
            lambda: [],
            poll_interval_seconds=0.1,
            observe=lambda event: first_cycle.set()
            if event.event_type == "cycle_completed" else None,
        )
        first_thread = Thread(target=first.run_until_shutdown)
        first_thread.start()
        self.assertTrue(first_cycle.wait(timeout=2))
        first.request_shutdown()
        first_thread.join(timeout=2)
        self.assertFalse(first_thread.is_alive())
        self.assertEqual(first.health_snapshot()["lifecycle_state"], "closed")
        with self.assertRaises(RuntimeError):
            first.run_until_shutdown()

        second_cycle = Event()
        second = AgentPlanMonitorSupervisor(
            FakeMonitor(),
            lambda: [],
            poll_interval_seconds=0.1,
            observe=lambda event: second_cycle.set()
            if event.event_type == "cycle_completed" else None,
        )
        second_thread = Thread(target=second.run_until_shutdown)
        second_thread.start()
        self.assertTrue(second_cycle.wait(timeout=2))
        second.request_shutdown()
        second_thread.join(timeout=2)
        self.assertFalse(second_thread.is_alive())
        self.assertGreaterEqual(second.health_snapshot()["cycles_completed_total"], 1)
        self.assertEqual(second.health_snapshot()["lifecycle_state"], "closed")


if __name__ == "__main__":
    unittest.main()
