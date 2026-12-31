# Phase 142 — Durable agent task journal adapter

## Delivered

- `automation/agent_task_journal.py` adapts the bounded agent loop's lifecycle callback to the existing SQLite-backed `TaskRuntime`.
- Each checkpoint is recorded through the authorized, versioned `task.progress` event API.
- The adapter verifies the task is still running, the expected worker owns the lease, and the lease has not expired.
- Compare-and-swap version tracking prevents this agent from silently overwriting progress from another actor.
- Only a small allowlist of operational counters and error type names is persisted. Prompts, model content, tool arguments, credentials, and tool outputs are excluded.

## Integration

Construct the journal after a worker claims the task, then pass it as the execution loop's `on_event` callback. The task runtime must grant the actor `task:read` and `task:progress` for that task.

## Safety and limitations

- This is a durable lifecycle journal adapter, not a full resumable execution engine.
- It does not persist model messages or intermediate tool outputs.
- It does not renew worker leases. The worker must renew leases through the task store and coordinate version changes; a stale journal fails closed.
- It does not make external tool actions exactly-once. A crash between external side effect and checkpoint remains an ambiguous outcome; do not automatically replay it.
- The caller must still complete/fail/cancel the task through TaskRuntime after the agent loop returns.
- Journal write failures propagate and stop the agent loop.

## Validation

Regression tests cover checkpoint persistence, sensitive-field exclusion, stale versions, worker identity, lease expiry, event allowlisting, and authorization failures. CI on the exact pull request head is required before merge.


## Claim-generation fencing (current main)

Each successful `DurableTaskEngine.claim()` increments a persisted monotonic `lease_generation` and returns that generation only in the claimant's claim response. Public task reads and task listings omit it. Every worker heartbeat, completion, failure, and rejection must present the exact generation returned by its own claim. Worker ID alone is not a lease credential: if the same worker ID is reused after expiry/recovery, an old process cannot renew or publish against the newer claim.

The migration is additive for existing SQLite databases (legacy rows start at generation 0; first new claim becomes generation 1). This fence protects journal state transitions, not external side effects: the executor must still stop or reconcile an old process before retrying side-effecting work. The durable task journal remains distinct from the production skill worker and does not itself certify sandbox isolation.

Acceptance tests cover same-worker-ID reclaim, old-generation heartbeat/complete/fail/reject rejection, claim-only generation visibility, and legacy-schema migration. Exact-head CI is required before production use.


## Worker integration update — claim-generation propagation

The durable skill worker now carries the exact `lease_generation` returned by `claim()` through every subsequent operation: heartbeat renewal, task rejection, completion, failure and exception handling. It refuses to invoke a skill if a claim response omits or malforms the generation. Regression coverage exercises successful generation-bound transitions, missing-generation fail-closed behavior, heartbeat renewal and commit-response recovery.

This closes the caller/API mismatch for the durable journal. It does **not** stop a running in-process skill after lease loss and does not integrate the gate-first Docker supervisor. The worker remains an in-process bridge and is not approved as a production isolation boundary.
