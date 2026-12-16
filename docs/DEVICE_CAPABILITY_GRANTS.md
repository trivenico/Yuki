# Paired-device capability grants

**Status:** authenticated owner management API composed; execution remains disabled by an empty reviewed allowlist.

`DeviceCapabilityGrantStore` records a single exact capability for one active
paired device, under one owner, with an explicit expiry and append-only audit
events. It uses the same private SQLite database and write transaction domain
as device pairing, so grant creation and authorization checks serialize against
device revocation.

## Security contract

- The caller must supply a reviewed capability allowlist. An empty allowlist
  denies every capability; wildcard and administrative capabilities are
  rejected.
- Only the owner may create or revoke grants. The API must derive `actor_id`
  from the authenticated owner session, never from request JSON.
- A grant is bound to one owner, one device and one capability. There is no
  wildcard, group, workspace-wide or implicit inheritance.
- Grants expire within 60 seconds to 90 days. Revoked or expired grants never
  authorize work.
- Device revocation immediately makes all its grants ineffective because every
  authorization lookup also verifies the active paired-device row.
- Audit events are append-only at the SQLite layer.
- The store does not establish that a task handler is safe, does not sandbox
  execution and does not approve filesystem/network access.

## Integration gate

Do **not** pass `store.is_authorized` to `DeviceTaskQueue` or expose a grant
API until every capability maps to a reviewed, versioned task manifest and a
restricted Windows executor. The current launcher composes the grant store as the queue authorizer but keeps
its allowlist empty; therefore the effective policy remains deny-by-default.
The heartbeat agent is not a task executor.
