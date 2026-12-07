# Specialist worker service lifecycle

The specialist worker service provides an explicit long-running process lifecycle around Yuki's bounded recovery/execution cycle.

## Lifecycle

- WorkerSupervisor.run_forever() repeatedly invokes run_cycle().
- stop_event is supplied by the deployment process and observed between cycles and during idle/error waits.
- Idle polling and capped exponential error backoff are configurable and bounded.
- Consecutive errors stop the service at a configured threshold.
- Immutable health snapshots expose counters, timestamps, stable error codes, and stop reason. Exception text and task payloads are not included.
- Health callback failures propagate to the process supervisor rather than being silently hidden.

## Recovery and execution guarantees

Every cycle first performs authorized expired-lease recovery, which records interrupted tasks rather than replaying them, then executes a bounded task batch. Approved-only task claiming remains enforced by the durable store. Per-task lease heartbeats continue during handlers. The service does not automatically retry failed or interrupted tasks, and does not claim exactly-once external side effects.

Shutdown is cooperative: a stop request does not forcibly interrupt an in-flight provider call. The current handler and lease heartbeat are allowed to finish; the worker then verifies current lease ownership before recording completion. Use the deployment platform's termination grace period accordingly.

## Deployment

Run run_forever() in an explicitly managed process with a trusted service actor. The runtime authorization callback must grant task:recover, task claim/read, lease renewal, completion and failure only to that service identity. Never accept the service actor ID from an end-user request.

This implementation uses the existing SQLite lease store and is intended for a single host/local filesystem. Multi-host coordination requires a shared transactional database and distributed lease/locking design.
