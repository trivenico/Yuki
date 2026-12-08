# Specialist worker service lifecycle

The specialist worker service provides an explicit long-running process lifecycle around Yuki's bounded recovery/execution cycle.

## Lifecycle

- `WorkerSupervisor.run_forever()` repeatedly invokes `run_cycle()`.
- `stop_event` is supplied by the deployment process and observed between cycles and during idle/error waits.
- Idle polling and capped exponential error backoff are configurable and bounded.
- Consecutive errors stop the service at a configured threshold.
- Immutable health snapshots expose counters, timestamps, stable error codes, and stop reason. Exception text and task payloads are not included.
- Health callback failures propagate to the process supervisor rather than being silently hidden.

## Recovery and execution guarantees

Every cycle first performs authorized expired-lease recovery, which records interrupted tasks rather than replaying them, then executes a bounded task batch. Approved-only task claiming remains enforced by the durable store. Per-task lease heartbeats continue during handlers. The service does not automatically retry failed or interrupted tasks, and does not claim exactly-once external side effects.

Shutdown is cooperative: a stop request does not forcibly interrupt an in-flight provider call. The current handler and lease heartbeat are allowed to finish; the worker then verifies current lease ownership before recording completion. Use the deployment platform's termination grace period accordingly.

## Service identity and least-privilege authorization

The worker does not authenticate as a human user. The deployment host supplies a stable, non-interactive `service_actor_id` to `SpecialistTaskWorker` and constructs `TaskRuntime` with a trusted authorization callback. Never accept the service actor ID or its permissions from an end-user request, agent manifest, task payload, or model output.

The current worker execution path requires these delegated grants for that service identity:

- `task:recover` — recover expired leases.
- `task:progress:any` — append specialist execution/audit progress for owner-scoped tasks.
- `task:lease:renew:any` — renew the current worker lease.
- `task:complete:any` — complete a task owned by the requesting user.
- `task:fail:any` — record a task failure for a user-owned task.

Task claiming is performed through the trusted `WorkflowRunStore` worker-claim path, which enforces approval state; it is not a `TaskRuntime` action permission. The worker does not need `task:read:any` or `task:artifact:any`. Do not grant either permission as a convenience. The worker's service principal should not receive user-management, agent-management, task-cancellation, or general administrative permissions.

The repository now provides `automation/worker_service_principal.py` as a reusable, fixed-allowlist authorization primitive. A host composes it with its existing human-user policy:

```python
from automation.worker_service_principal import (
    WorkerServicePrincipal,
    build_worker_task_runtime,
)

worker_principal = WorkerServicePrincipal("svc:yuki-specialist-worker")
task_runtime = build_worker_task_runtime(
    store=workflow_store,
    service_principal=worker_principal,
    auth_service=built_in_auth_service,
    user_authorize=host_user_authorize,
)
# The factory validates that the reserved actor is not a human account and
# binds the worker's fixed grants to this exact injected WorkflowRunStore.
# Pass this exact task_runtime to the coordinator, worker factory and supervisor.
# Set SpecialistTaskWorker.service_actor_id to worker_principal.actor_id.
```

The reserved worker identity is evaluated only against the fixed five-action allowlist and is never delegated to the human-user policy. Other actors are delegated to the host policy, with authorization exceptions failing closed. The validator checks the reserved actor ID against the current human-account inventory and fails startup if the inventory is unavailable or the ID collides. Task-scoped worker grants reject empty or malformed task IDs; fleet-wide recovery accepts only the empty task ID. This helper does not persist identities, authenticate network callers, or grant the service actor a human login. The host must generate/configure the actor ID, keep it out of end-user-controlled inputs, and use it only in trusted worker composition.

These grants are not roles provisioned by `BuiltInAuthService`. That service currently defines human `admin`, `operator`, and `user` roles; it does not create specialist worker service accounts or persist arbitrary task-action grants. A test fixture granting the permissions is not evidence that a production host has provisioned them.

## Host integration boundary and current status

`automation/worker_host_bootstrap.py` provides explicit POSIX fleet startup and cooperative shutdown. It requires the POSIX multiprocessing adapter and a single-threaded main-thread bootstrap phase. `automation/specialist_worker_deployment.py` composes the worker, supervisor, activation authority, and process manager. `automation/specialist_worker_host.py` now provides `compose_specialist_worker_host()`: it validates the reserved service identity, binds one shared task runtime, creates the existing coordinator against that exact runtime, checks every configured agent against the coordinator's enabled/emit/catalog-capability registry and the approved activation registry, and preflights the complete fleet before returning an explicit `host.start()` / `host.stop()` lifecycle. `automation/specialist_worker_factory.py` remains the provider-manager handler factory for deployments that use that integration path.

The authenticated API can receive an injected fleet for health/audit inspection and an explicitly confirmed stop request. It does not create the worker service identity, grant its permissions, or start the fleet. The current `scripts/run_web.py` web entrypoint also does not compose a `TaskRuntime` or specialist worker fleet. Therefore specialist workers are **not automatically deployed by starting the web API**.

A production host must currently perform these steps explicitly:

1. Provision a dedicated service identity and implement the authorization callback with only the grants listed above.
2. Construct one shared `WorkflowRunStore` and call `compose_specialist_worker_host()` with a coordinator factory that receives the composed `TaskRuntime`, a registry actor authorized for `agent:read`, the activation/health stores, and trusted worker specs. The returned coordinator, worker, and supervisor share that exact runtime.
3. Resolve handlers only from reviewed, enabled agent registrations and trusted host code. Keep activation checks enabled.
4. Construct each worker spec with `PosixMultiprocessingWorkerAdapter`, then call the returned host's `start()` before creating API-server, telemetry, or provider threads. The guarded bootstrap rejects non-POSIX adapters and multithreaded startup.
5. Register the returned host's `stop()` with the host's graceful shutdown path and configure a termination grace period longer than the worker's bounded cooperative shutdown window.
6. If the API needs worker health/audit/stop endpoints, inject that same fleet and its audit store into `build_conversation_runtime()`; do not make the API process an implicit worker bootstrapper.

The composition boundary and focused CI tests now exist, but the runnable production host entrypoint, real service-identity provisioning/authorization integration, and clean-target lifecycle acceptance test remain release work. The composition API deliberately accepts trusted host factories and callbacks; it does not invent or provision them. Do not describe the worker fleet as production-deployed until those host-specific pieces and a clean-host lifecycle test have been verified.

## Deployment limits

This implementation uses the existing SQLite lease store and is intended for a single host/local filesystem. Multi-host coordination requires a shared transactional database and distributed lease/locking design. A stop request does not forcibly interrupt a blocked synchronous provider read; that call ends only when it returns or its configured timeout expires.
