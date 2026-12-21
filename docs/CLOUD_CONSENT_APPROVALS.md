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

## Integration boundary

This module is a storage/verifier component; it does not authenticate users,
render an approval UI, or automatically enable cloud inference. The canonical
launcher and authenticated cloud-consent API still require host composition
of the approval store, trusted identity resolution and durable audit writer.
Until that complete composition is present and verified, cloud inference must
remain fail-closed. The current public-data-only restriction is intentional.
