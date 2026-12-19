# Task ownership and desktop isolation

The durable workflow store supports an immutable owner digest on each newly
created task. The raw authenticated actor ID is not stored in the workflow
row; the store derives a SHA-256 digest and uses it for owner-filtered reads,
lists, and optional worker claims.

## Runtime rules

- Task creation derives the owner only from the authenticated `actor_id`
  supplied by the trusted host authorization boundary.
- Idempotency keys are namespaced by owner, so two accounts may safely use
  the same client-generated key without sharing or colliding with each
  other's task record.
- Task listing, summaries, detail reads, event reads, approval, progress,
  artifact updates, completion, failure, cancellation, and retry first
  resolve the task through the owner-scoped store API.
- Explicit retries preserve the original owner's scope and receive a fresh
  task ID and approval state.
- A worker operating for one desktop identity must be constructed with
  `claim_owner_id`; both serial and parallel worker paths pass that owner to
  `WorkflowRunStore.claim_next`. Omitting it retains the legacy trusted
  supervisor behavior that can claim across owners; it is not appropriate for
  a per-user desktop worker.
- A supervisor must use the same `recovery_owner_id` as the worker claim owner.
  Expired-lease recovery filters by that owner digest, so one user's recovery
  cycle cannot interrupt another user's running tasks. The same owner digest
  is required atomically by the storage-layer lease-renewal and terminal
  completion/failure updates, not just by the initial task claim.
- The local single-user runtime binds both claim and recovery to
  `LOCAL_OPERATOR_ACTOR` explicitly.
- Rows created before owner scoping have a null owner digest. They remain
  inaccessible through owner-scoped TaskRuntime APIs. Do not bulk-assign
  historical rows to the currently logged-in user; migration requires a
  separately verified ownership source.

## Security boundary

The digest is a storage partition key, not an authentication credential or
authorization proof. The host must authenticate the actor and authorize each
operation. Owner scoping is an additional isolation layer, not a replacement
for the permission callback. The shared desktop worker must remain disabled
until its claim loop is proven to pass the current authenticated owner on
every claim and cannot retain work across logout or account switching.

## Validation

The task-runtime regression suite covers cross-owner list/read/event/cancel
isolation, same idempotency key across two owners, legacy unowned-row
invisibility, and owner-restricted worker claims. CI remains the source of
truth for execution results.


## Authenticated desktop worker

The native desktop composes a bounded worker over the same TaskRuntime and
WorkflowRunStore used by task planning, approval, listing and progress. The
worker uses a distinct internal service principal limited to completion,
failure, lease renewal and recovery; it cannot create, approve, list or cancel
user tasks.

The desktop controller replaces the startup-time owner resolver with a
session-bound callback tied to its exact AuthenticatedDesktopIdentity. If that
session expires, logs out, or another account signs in, the callback returns
no owner and the worker stops claiming additional tasks. The owner captured at
claim time is also passed to lease heartbeats and terminal writes, and SQLite
checks it in the same conditional update as the lease/version fence. The supervisor
resolves the owner once for expired-lease recovery, and the worker resolves
again before every claim. A supervisor cycle lock rejects overlapping
user-triggered cycles.

The UI exposes one explicit **Run approved work** action. It executes off the
Qt event thread, processes at most three tasks serially, and does not start a
daemon, scheduler or background loop at application startup. Approval-required
tasks remain ineligible until the normal exact-version, live-session approval
flow has completed. Provider calls use the selected provider and cloud routing
is disabled in this desktop worker composition.

This does not forcibly interrupt a synchronous provider call already in flight
when logout occurs. The controller bridge drains active specialist operations
before logout completes; the worker checks the bound session before its next
claim. Process-level termination and external side-effect reconciliation
remain separate deployment concerns.
