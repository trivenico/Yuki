# Coding task ownership

Coding tasks can now be created with an authenticated owner identity. The store persists only a SHA-256 digest of that identity and provides explicit owner-scoped reads:

- `create(..., owner_id=...)` binds a new task to the owner.
- `get_for_owner(task_id, owner_id=...)` returns a task only when its owner digest matches.
- `list_for_owner(owner_id=...)` never includes another owner's tasks.
- Existing rows migrate additively with `owner_hash=NULL`; they are excluded from owner-scoped reads and are not silently assigned to a user.

The legacy `get` and `list_tasks` methods remain trusted internal APIs for compatibility. They must not be exposed directly through user-facing routes. Callers must derive `owner_id` from the authenticated session, never from request JSON or query parameters.

Idempotency remains globally unique in this iteration. Reusing an existing key from another owner raises a conflict rather than disclosing or returning the existing task. A later schema revision can scope idempotency uniqueness to owner without weakening existing key history.

This change does not yet expose user-facing coding-task routes or owner-scope execution attempts. Those must be implemented before ordinary users are granted access to coding execution history. Privileged reconciliation remains admin/operator-only.
