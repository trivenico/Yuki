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

## Authenticated management API

The runtime exposes these owner-session endpoints:

- `GET /v1/device-capabilities` — list the owner's active grants.
- `GET /v1/device-capabilities/audit` — read the owner's bounded audit history.
- `POST /v1/device-capabilities` — create one exact device/capability grant with a bounded expiry.
- `POST /v1/device-capabilities/{grant_id}/revoke` — revoke an owned grant.

The API derives owner and actor identity from the authenticated session. It
rejects owner/actor fields in request bodies, duplicate JSON keys, non-standard
JSON constants, oversized bodies, malformed paths and bearer credentials with
embedded whitespace. Prefix-lookalike paths are delegated to the downstream
application rather than being captured by the capability API.

## Integration gate

The API may be mounted while its allowlist is empty so owners and operators can
inspect the management surface, but grant creation remains denied. Do **not**
add a capability to the launcher allowlist or enable task execution until that
capability maps to a reviewed, versioned handler manifest and a restricted
Windows executor with explicit filesystem/network boundaries and tests.

The heartbeat agent is not a task executor. The queue must continue to fail
closed if a capability authorizer is missing, mismatched or unavailable.
