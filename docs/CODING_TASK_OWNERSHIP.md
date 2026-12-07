# Coding task ownership

Coding tasks can now be created with an authenticated owner identity. The store persists only a SHA-256 digest of that identity and provides explicit owner-scoped reads:

- `create(..., owner_id=...)` binds a new task to the owner.
- `get_for_owner(task_id, owner_id=...)` returns a task only when its owner digest matches.
- `list_for_owner(owner_id=...)` never includes another owner's tasks.
- Existing rows migrate additively with `owner_hash=NULL`; they are excluded from owner-scoped reads and are not silently assigned to a user.

The legacy `get` and `list_tasks` methods remain trusted internal APIs for compatibility. They must not be exposed directly through user-facing routes. Callers must derive `owner_id` from the authenticated session, never from request JSON or query parameters.

Idempotency remains globally unique in this iteration. Reusing an existing key from another owner raises a conflict rather than disclosing or returning the existing task. A later schema revision can scope idempotency uniqueness to owner without weakening existing key history.

This change does not yet expose user-facing coding-task routes or owner-scope execution attempts. Those must be implemented before ordinary users are granted access to coding execution history. Privileged reconciliation remains admin/operator-only.

## Execution attempt ownership

Execution attempt reservations inherit the task's owner digest. The execution store provides `list_attempts_for_owner` and `get_attempt_for_owner`, and its migration adds a nullable owner digest to existing attempt rows. Legacy attempts with no owner digest are excluded from owner-scoped reads. The raw execution key hash remains private and is never returned by attempt metadata APIs.

The privileged reconciliation API remains admin/operator-only. Do not expose its global listing or reconciliation operations to ordinary users. Owner-scoped execution read routes should derive the digest from the authenticated principal and call only the owner-scoped store methods.

## Owner-facing execution history API

When a coding execution store is configured in the conversation runtime, authenticated users can read their own attempt history at `GET /v1/my/coding-executions/attempts` and a single attempt at `GET /v1/my/coding-executions/attempts/{attempt_id}`. The API derives the owner digest from the resolved bearer session and uses only owner-scoped store methods. Cross-owner and legacy unowned attempts return the same not-found response. This API is read-only; reconciliation remains restricted to the separate admin/operator API.
