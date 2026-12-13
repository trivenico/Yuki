# Sandbox execution operations

The approval-bound execution path is an opt-in developer feature. It is disabled by default and is not a production sandbox or a safe way to run arbitrary untrusted code.

## Process separation

- The web/API process authenticates the owner, creates an exact-task approval, and queues a durable task.
- The worker process is started separately with `python -m scripts.run_sandbox_worker`.
- The worker claims only `sandbox.execution.v1` tasks. It does not claim ordinary specialist tasks.
- Both processes must use the same configured Yuki workspace and authentication database. Task and audit state are stored under `sandbox-execution-state/`.

## Enablement requirements

Keep `sandbox_execution_enabled: false` unless an operator has reviewed the host and daemon. Enabling requires:

1. A reviewed allow-list of immutable image references in `sandbox_execution_allowed_images` (each must be `name@sha256:<64 lowercase hex>`).
2. A dedicated sandbox workspace below the configured Yuki workspace; it must not overlap private task or audit state.
3. A non-root worker account and a dedicated, preferably rootless Docker daemon. Access to a rootful Docker socket is effectively host-administrator access.
4. An absolute, operator-selected Docker executable path in `sandbox_execution_docker_binary` and a controlled process environment. The runtime resolves the path and checks that it is executable. Do not expose host credentials or secrets in the sandbox workspace.
5. TLS, authenticated API access, backups for auth/task/audit databases, monitoring, and an operator process for manual reconciliation of unknown outcomes.

The current container runner is POSIX-only and enforces digest-pinned images, no network, read-only root, non-root container identity, dropped capabilities, no-new-privileges, resource bounds, workspace read-only by default, bounded output, timeouts and container cleanup. The dedicated workspace is required to be owned by the worker account and is restricted to mode `0700` on POSIX hosts. These are defense-in-depth controls, not proof that the host or Docker daemon is isolated. A trusted host-side runtime attestation/collector and independent security review are not implemented.

## API flow

1. Create an owner-scoped goal: `POST /v1/sandbox/goals`.
2. Request approval for the exact task: `POST /v1/sandbox/approvals`.
3. Submit with the returned approval ID and a unique `Idempotency-Key`: `POST /v1/sandbox/goals/{goal_id}/tasks`.
4. Poll owner-scoped task status: `GET /v1/sandbox/tasks/{task_id}` or list a goal's tasks. A successful task response includes the bounded return code, stdout and stderr; only the owning authenticated user can retrieve them.
5. Cancel a queued task with `DELETE /v1/sandbox/tasks/{task_id}`.

The approval fingerprint binds task ID, immutable image, argv, workspace, timeout, write permission and output limit. Approval is checked against the live session and consumed atomically immediately before dispatch. A duplicate idempotency key returns the same durable task only when actor, approval and fingerprint match.

## Recovery

- Each execution task has exactly one attempt. Expired execution leases are recorded as `task.outcome_unknown` and terminally failed rather than automatically replayed; inspect the task and audit trail before any new approval or submission.
- An uncertain external side effect is marked `task.outcome_unknown` and requires manual reconciliation. Never blindly retry it.
- The worker is serial and uses a durable singleton lease to prevent concurrent supervisors. A crashed process may hold the lease for up to 180 seconds; the next worker then cleans task-labeled orphan containers before marking expired tasks unknown. Do not scale replicas until concurrency, quotas, leases and host isolation are reviewed.
- Graceful SIGINT/SIGTERM stops polling between task boundaries; configure the process supervisor with a shutdown allowance longer than the maximum command timeout plus cleanup.

## Known gaps

- No trusted host-side runtime attestation, container escape assessment, or privileged evidence collector.
- Container UID/GID mapping against the host-owned workspace has not been validated against a real rootless/rootful Docker deployment. The mocked/unit test suite does not prove that a container can read or write the mounted directory; verify this in a disposable Linux acceptance environment before enabling execution.
- No per-user execution quotas or API rate limits.
- No multi-host task/nonce coordination; SQLite is a single-host store.
- The API approval endpoint is a human authorization workflow, not a policy engine for model-generated commands.
- This feature must not be described as production-ready or enabled on a shared/rootful Docker host.
