# Cloud consent approval references

Yuki's cloud-consent grant service accepts an approval verifier callback. The
callback must prove that a trusted, authenticated human explicitly approved
the exact request. A client-provided boolean or a caller-chosen string is not
approval evidence.

## Durable one-shot reference store

`core.cloud_consent_approval.SQLiteOwnerApprovalReferenceStore` supplies a
SQLite-backed primitive for that verifier contract:

- `issue()` is called by a trusted host/UI only after an explicit owner action.
- The record is bound to a human `Principal`, task ID, `public` classification,
  prompt SHA-256 digest and provider-destination SHA-256 digest.
- References are random, short-lived (1–900 seconds), and only their hashes
  plus hashed owner/task identifiers are stored.
- `consume()` matches the complete binding and performs one conditional
  transaction. Concurrent attempts have at most one winner.
- `revoke()` invalidates an unused reference for its owner.
- `purge_expired(limit=...)` deletes a bounded batch of expired rows.

Example host composition:

```python
approval_store = SQLiteOwnerApprovalReferenceStore(
    workspace / "cloud-approvals.sqlite3"
)
grant_service = CloudConsentGrantService(
    consent_store,
    verify_owner_approval=approval_store.consume,
    audit=durable_audit_writer,
)
```

The host must derive the `Principal` from its authenticated session, compute
the prompt and provider destination digests from the exact outbound request,
and call `approval_store.issue()` only as the result of a deliberate approval
interaction. It must never expose an endpoint that lets an unauthenticated
caller mint references or let the model approve its own cloud transfer.

## Authenticated owner approval API

The strict canonical launcher composes the approval store and grant service
from the production workspace. The authenticated endpoint
`POST /v1/cloud-consent/approvals` accepts only task ID, public classification,
prompt digest, provider destination digest and an optional bounded TTL. It
first calls the shared production authorization gateway with the distinct
`provider:cloud_consent:approve` action and exact request binding, then issues
the one-shot reference. A policy that does not explicitly allow this action
fails closed. The client must invoke this endpoint only after a clear owner
confirmation UI; it is not a model/tool action.

The returned reference is submitted to
`POST /v1/cloud-consent/grants`, where the grant service consumes it once.
Both operations require an authenticated human session and a fresh
independent audit-anchor verification. Approval and grant lifecycle events
are written to the durable authorization audit chain.

## Integration boundary

The canonical strict launcher now constructs the approval store, cloud grant
store and lifecycle audit adapter in the private production workspace. The
authenticated API exposes the separate approval action, and the runtime mounts
it only with the paired grant and approval stores. This still does not provide
a complete end-user confirmation dialog or authorize provider execution.

The cloud-generation resource boundary must independently consume the
request-bound grant through the shared authorization policy before any payload
leaves the local runtime. Until that dispatch enforcement and a real owner
confirmation UI are verified end to end, cloud inference must remain
fail-closed. The public-data-only restriction is intentional.
