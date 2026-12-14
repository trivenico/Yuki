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
- A worker that is operating for one desktop identity must pass that identity
  as `owner_id` to `WorkflowRunStore.claim_next`. Omitting it retains the
  legacy trusted-supervisor behavior that can claim across owners; it is not
  appropriate for a per-user desktop worker.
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
