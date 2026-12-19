# Owner-scoped permanent conversation deletion

## Scope

This change recovers the narrow permanent-deletion capability from historical PR #734 onto the current shared-runtime integration base. It deletes one authenticated owner's conversation and its database-linked message, generation-run and lease records. It is not account-wide erasure.

## API

`DELETE /v1/conversations/{conversation_id}`

- Requires a valid authenticated bearer session.
- Owner identity is derived from the authenticated principal; request-supplied owner IDs are never accepted.
- Unknown and foreign-owner identifiers return the same `404 not_found`.
- A generation tracked by this API process returns `409 generation_active`.
- A durable generation lease in the shared database also blocks deletion, including an expired lease. Lease expiry alone does not prove that a paused worker has stopped.
- A durable `owner_work_fences` row blocks deletion while account erasure is active and returns `409 account_erasure_in_progress`; ordinary generation conflicts remain `409 generation_active`.
- Successful deletion uses a single SQLite write transaction and relies on declared foreign-key cascades.
- The API returns `{"deleted": true}` only after the database transaction commits.

## Concurrency and recovery

The API serializes deletion against generation registration in its in-process lock. The store repeats the owner lookup, owner-erasure fence check and lease check under `BEGIN IMMEDIATE`, protecting separate API processes that share the same database. The same owner fence also blocks conversation creation, message appends, lease acquisition/renewal, checkpoint updates and archival. A running generation is marked cancelled when it attempts terminal completion after fencing, allowing the coordinator to drain it without accepting a late success. This PR supplies the shared-store fence and owner-wide conversation deletion primitives; wiring every other data store and the account-erasure coordinator to them remains a separate integration requirement. The coordinator must install the fence transactionally, drain active work, then call `delete_all_owner_conversations` with the matching request ID; the fence tombstone remains to prevent the owner from resuming conversation writes. A stale lease intentionally blocks deletion until a separately supervised recovery procedure proves the old worker cannot resume and releases the exact lease token.

This implementation does not claim distributed fencing across independent databases or hosts. The current store's lease acquisition policy remains unchanged; this PR does not import historical PR #734's separate lease-expiry behavior change.

## Data lifecycle limits

This operation does not erase:
- owner memories, learning records, knowledge indexes or graph exports;
- OAuth credentials or remote provider grants;
- provider-side prompt retention or external tool copies;
- logs, audit records, exports, snapshots, SQLite WAL history or backups.

Logical row deletion is not a guarantee of physical erasure from backups or storage media. Account-wide deletion requires a durable cross-store coordinator, deletion ledger, retry/reconciliation, retention policy, key lifecycle and independently verifiable backup expiry. Do not represent this endpoint as fulfilling that larger requirement.

## Acceptance evidence still required

- Exact-head unit/integration CI on supported Python and operating-system matrix.
- Cross-owner non-disclosure, FK cascade, active-generation, owner-erasure fence and cross-process lease tests.
- Integration tests against the account-erasure coordinator and every owner-scoped store for fence installation, drain, idempotent retries and owner-wide deletion.
- Live PostgreSQL integration if PostgreSQL is a supported production backend; SQL translation tests alone are insufficient.
- Browser/client destructive-action confirmation and end-to-end UX.
- Audit-event policy, rate-limit and CSRF review for browser deployments.
- Backup/WAL retention and deletion propagation design.

## Validation status

The change includes focused unit/API tests. No local tests were run during authoring. Exact-head GitHub Actions and independent security review are required before merge. Yuki remains not production-ready.
