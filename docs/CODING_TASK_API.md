# Authenticated coding task API

The coding task API is an optional ASGI layer mounted when
`coding_task_store` is supplied to `build_conversation_runtime`.

## Owner-facing routes

All routes are under `/v1/my/coding-tasks`. The owner is derived exclusively
from the authenticated bearer session; request bodies and query strings cannot
select an owner.

- `GET /v1/my/coding-tasks?state=draft&limit=50` — list own tasks.
- `POST /v1/my/coding-tasks` — create a draft. Requires an
  `Idempotency-Key` header and JSON `{"goal":"...","workspace":"..."}`.
- `GET /v1/my/coding-tasks/{task_id}` — retrieve an owned task.
- `PUT /v1/my/coding-tasks/{task_id}/plan` — update a draft plan with
  `expected_version`.
- `PUT /v1/my/coding-tasks/{task_id}/patch` — attach a bounded unified Git
  diff to a draft with `expected_version`.
- `POST /v1/my/coding-tasks/{task_id}/submit` — submit a draft for review.
- `POST /v1/my/coding-tasks/{task_id}/cancel` — cancel an eligible task.
- `DELETE /v1/my/coding-tasks/{task_id}` — delete an owned draft using
  `expected_version`. Submitted, approved, completed, rejected, and cancelled
  records are retained to preserve the review and execution audit trail.

There is intentionally no user-facing approve, execute, apply-patch, commit,
push, or merge endpoint. Approval remains a separate privileged/human workflow.
The API returns 404 for tasks not owned by the authenticated user, including
legacy unowned records.

## Concurrency and safety

Store mutations accept an optional owner identity and include its SHA-256
owner digest in the same SQL read/update/delete predicate. This avoids a
check-then-mutate ownership race. The existing store methods without an owner
remain trusted internal compatibility APIs and must not be exposed directly.

Requests have bounded bodies, strict object shapes, bounded query parameters,
version checks, and generic errors. Responses are marked `no-store` and
`nosniff`. Task responses omit the internal owner digest.

The coding task store currently uses SQLite and is suitable for a single host
with a local filesystem. Multi-host deployment requires a shared transactional
database and distributed concurrency controls. This API stores plans and patch
proposals; it does not itself execute commands or apply patches.
