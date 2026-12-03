# Delegated-plan lifecycle monitoring

Yuki's delegated-plan lifecycle monitor is split into two deliberately separate
layers:

1. `AgentPlanLifecycleMonitor` polls one explicitly authorized plan, evaluates
   terminal task events, reconciles durable verification receipts, and creates
   bounded approval-gated follow-up plans. It never approves or dispatches them.
2. `AgentPlanMonitorSupervisor` runs bounded polling cycles on a host-owned
   service thread. It consumes a trusted callback that returns a finite snapshot
   of `MonitoredPlan(owner_id, plan_id)` subscriptions.

## Host composition contract

Yuki provides `AgentPlanMonitorSubscriptionStore` as the durable opt-in
registry. Owners call `subscribe(owner_id, plan_id)` and
`unsubscribe(owner_id, plan_id)` through an authenticated host surface. The
owner authorizer uses separate `agent:lifecycle:subscribe` and
`agent:lifecycle:unsubscribe` actions. The monitor service reads active
subscriptions through `list_for_monitor(service_actor_id, limit)`, which
requires the separate `agent:lifecycle:subscriptions:read` service permission.
The host may also supply an equivalent registry adapter. Wire the supervisor
reader as a bounded call to that store, for example:

```python
list_monitored_plans = lambda: subscriptions.list_for_monitor(
    service_actor_id="yuki-monitor-service",
    limit=100,
)
supervisor = AgentPlanMonitorSupervisor(monitor, list_monitored_plans)
```

The host registry reader must:

- Return only plans the service is explicitly authorized to monitor.
- Enforce owner/tenant isolation before returning any entry.
- Return a tuple or list no larger than the configured cycle limit.
- Avoid accepting owner IDs or plan IDs from task/model output as authorization.
- Remove or disable subscriptions when monitoring consent or access is revoked.

The subscription store validates owner/plan identifiers, persists opt-in
state, and enforces service-level enumeration authorization. Unsubscribed plans
are omitted from subsequent reads. The supervisor validates returned record
shape, identifiers, duplicate entries, and cycle bounds. The monitor independently authorizes every owner/plan poll and the
underlying coordinator/runtime independently authorize reads. Registry callback
errors fail the cycle closed. Individual plan failures are isolated and reported
only by bounded identifiers and exception type, not raw exception messages.

## Lifecycle and operations

The host owns process creation, signal handling, restart policy, and thread joining.
Construction and import start no threads. Call `run_until_shutdown()` from the
host-owned service thread and `request_shutdown()` from the host's shutdown path.
The active bounded poll is allowed to unwind; no new plan poll starts afterward.
The host must join the service thread before treating shutdown as complete.

The lifecycle monitor persists per-task event cursors and replan rounds. The host
subscription registry remains the source of truth for which plans are monitored;
the monitor's cursor database is not a subscription or permission store.

Follow-up plans remain approval-gated. This supervisor does not invoke the worker
supervisor, dispatch tasks, retry side effects, change task permissions, or bypass
the normal approval/lease checks. A separate host composition may run this service
alongside the existing worker service, sharing only the intended runtime services.

## Validation status

The focused supervisor tests cover bounded registry snapshots, malformed and
duplicate subscriptions, per-plan failure isolation, shutdown during a poll, and
configuration limits. Full CI and cross-platform validation are still required
on the exact branch head before merge or production deployment.
