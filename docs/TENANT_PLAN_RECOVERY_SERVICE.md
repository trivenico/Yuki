# Tenant plan recovery service composition

Yuki reuses the bounded `AgentPlanMonitorSupervisor` and its existing
owner-consented `AgentPlanMonitorSubscriptionStore`. The tenant adapter is
`TenantPlanRecoveryMonitor`:

- The subscription registry stores a principal and plan reference, not a tenant
  identity or an execution grant.
- The adapter calls a trusted host `resolve_owner(principal_id, plan_id)`
  callback. That callback must resolve a real authenticated/authorized
  `TaskOwnerContext`; it must never infer tenant identity from task payloads,
  plan contents, database enumeration, or model output.
- The trusted `coordinator_factory(owner_context)` must return a coordinator
  bound to that exact owner context, with its normal authorization callbacks,
  tenant plan/task stores, capability routing, and independent evaluator.
- The adapter verifies the coordinator owner and returned plan's tenant,
  principal, and plan ID before accepting the recovery result.
- The existing supervisor bounds subscription enumeration, isolates per-plan
  failures, supports graceful shutdown, and reports sanitized health state.
- Unsubscribing prevents future cycles from polling that plan. An in-flight
  bounded recovery call is allowed to unwind.

## Operator factory

The existing service entry point remains the process boundary:
`YUKI_AGENT_PLAN_MONITOR_FACTORY=trusted_module:build_supervisor`.

The operator factory should construct:

1. The private SQLite subscription store with distinct owner-subscribe and
   service-read authorization callbacks.
2. A trusted owner resolver backed by authenticated host identity/tenant
   membership data.
3. A coordinator factory that constructs a tenant-bound
   `TenantAgentCoordinator` with tenant-scoped stores and an independent
   evaluator.
4. `TenantPlanRecoveryMonitor(resolve_owner=..., coordinator_factory=...)`.
5. `AgentPlanMonitorSupervisor(monitor, bounded_subscription_reader, ...)`.

Return that supervisor from the configured factory. Keep the factory module,
credentials, stores, evaluator, and authorization callbacks under operator
control. Do not derive imports or service configuration from model-generated
plans or task payloads.

## Recovery semantics

Each cycle reconciles only explicitly subscribed plans. It does not claim,
execute, approve, retry failed/interrupted tasks, or replay side effects.
Expired lease recovery remains a separate explicit operation requiring
`task:lease:recover` authorization for the exact task. Follow-up tasks remain
owner-approval gated. Per-plan failures are isolated and exposed as exception
types only; operator logs should correlate plan IDs without logging secrets or
untrusted task content.

This composition is opt-in. It does not start a background thread at import or
construction time; the existing service process owns lifecycle and shutdown.

## Aggregate operational telemetry

The supervisor exposes cumulative counters in `health_snapshot()`:

- cycles started, completed, and failed;
- subscriptions seen, successful polls, and per-plan failures;
- observer failures; and
- duration of the most recent cycle.

An optional trusted `observe(PlanMonitorEvent)` callback receives only
low-cardinality aggregate events (`cycle_started`, `registry_failed`,
`plan_failed`, and `cycle_completed`). Events deliberately omit tenant IDs,
principal IDs, plan IDs, task payloads, result text, and exception messages.
Only exception class names are exposed. Telemetry callback exceptions are
isolated and counted; they do not change recovery decisions.

The operator callback must be fast, non-blocking, and must not call back into
the supervisor. If durable audit records are required, the host should enqueue
these aggregate events into its own bounded audit pipeline. A telemetry outage
must never trigger a retry, approval, task dispatch, or lease recovery.

## Readiness and transient-failure backoff

The supervisor exposes `readiness_state` separately from process liveness.
Readiness becomes `ready` only while the service loop is running, after at
least one complete cycle with no registry or per-plan failures. It returns to
`not_ready` during shutdown or after a failure. Operators should use this
signal for readiness probes; a live process alone does not mean recovery is
working.

The service loop uses bounded exponential backoff after registry or per-plan
failures. The initial delay is `poll_interval_seconds`; repeated failed cycles
double the delay up to `max_backoff_seconds` (which is validated to be no more
than one hour and no less than the polling interval). A successful cycle resets
the delay. Shutdown interrupts the wait immediately. This backoff controls
monitor polling only; it does not retry failed tasks, replay tool calls, or
recover expired leases.

## Deployment and shutdown contract

The example systemd unit runs as a dedicated unprivileged account, gives the
service a private state directory, makes the rest of the filesystem read-only,
drops Linux capabilities, and enables additional kernel/device protections.
It is an example, not a drop-in deployment: verify the installed package path,
virtual environment, service account, and operator environment file on the
target host. The configured factory and its credentials must be readable only
by the service account and administrators.

All SQLite databases used by the factory (subscription registry, tenant plan
store, and tenant task store) must be placed under the service's protected
state directory or another explicitly provisioned private directory. Do not
place databases in the source checkout, shared temporary directories, or a
world-readable path. Backups must preserve restrictive permissions and be
tested for restore consistency.

The supervisor can stop between plans and interrupts its polling wait on
SIGTERM. It cannot forcibly interrupt a Python callback already executing.
Therefore the operator factory must configure finite database busy/connect
timeouts and finite network/provider timeouts for every callback it supplies.
Set systemd `TimeoutStopSec` above the measured worst-case bounded poll
duration. If a callback can block indefinitely, graceful shutdown is not
guaranteed; systemd may eventually force-kill the process. Do not claim
zero-downtime shutdown until those callback deadlines are enforced and tested.

A supervisor instance is single-use: once its service loop exits it is closed.
A process restart constructs a fresh supervisor and reopens the durable
subscription and tenant stores. Recovery remains idempotent through persisted
plan/task state, verification receipts, and task idempotency keys; the service
does not depend on in-memory counters or cursors for correctness.
