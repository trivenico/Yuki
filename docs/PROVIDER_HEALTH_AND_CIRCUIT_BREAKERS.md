# Provider health and circuit breakers

`automation.provider_health.ProviderHealthStore` keeps provider dependency
health separate from worker liveness. A supervisor heartbeat only establishes
that a worker is alive; a fresh positive provider probe is required before
`provider_available()` returns true.

## Signals

- Explicit provider probes are timestamped and become stale after the configured
  TTL. Missing, stale, negative, malformed, timezone-less, or future-dated state
  fails closed.
- Completed task outcomes record provider, agent, success/failure, bounded
  latency, and a stable optional error code. Per-provider history is capped.
- Consecutive failures open a circuit at the configured threshold. The circuit
  transitions to `half_open` after its cooldown, but remains unavailable until
  a caller records a successful explicit probe. A failed probe reopens it.
- Successful probes reset the failure counter and close the circuit.

## Safety boundaries

This store is telemetry and a dependency gate, not an agent router. It does not
select agents, grant permissions, retry tasks, or replay uncertain side effects.
The local provider-backed specialist worker now consumes this store as a fail-closed
execution gate when composed by `LocalBrainApplicationRuntime`: it requires a fresh
successful explicit probe for the atomically selected provider before each specialist
call and records bounded success/failure latency outcomes. A provider switch invalidates
the previous probe for the newly selected provider, requiring a new explicit provider
test. The provider ID plus provider instance are resolved under the same manager lock. The worker does not automatically retry or replay a task.
Probe scheduling, automatic failover, and cloud preference routing remain outside
this integration. The operator must run `yuki provider-test` after provider setup or
a provider switch before specialist tasks can execute. SQLite is single-host/local
filesystem storage; multi-host deployment requires shared transactional storage
and distributed coordination.

All database connections are closed deterministically after each operation.
