# Account erasure supervisor step contract

`core.account_erasure_worker.AccountErasureWorker` is a bounded dispatch primitive for a trusted host supervisor. It performs at most one stage per `run_once(owner_id, request_id)` call.

## Guarantees

- Reads the request through the owner-scoped erasure ledger before dispatch.
- Requires the complete, unique stage inventory defined by `ERASURE_STAGES`.
- Selects only the first stage that is not already completed.
- Stops at a blocked stage and returns its reason code; it never skips ahead.
- Stops at a running stage and reports `awaiting_worker_recovery`; it never treats lease expiry as proof that the old process stopped and never steals a lease.
- Dispatches exactly one explicit coordinator method. That method's `claim_stage` call remains the authoritative transactional ordering and lease check.
- Rejects unknown stage states, malformed stage inventories, missing adapters and malformed adapter results.
- Reports overall completion only when every required stage is marked completed in the ledger.

## Deliberate non-goals

This module is not a daemon, scheduler, process supervisor, API endpoint, or crash-recovery implementation. It does not create credentials, provision external destination adapters, reclaim abandoned leases, or loop until deletion finishes. A trusted host service must authenticate the owner, construct the coordinator with deployment-approved adapters and a trusted worker identity, invoke one step, persist/monitor the result, and explicitly schedule a later step or retry. A running lease requires a separate supervisor-proven worker fence before `AccountErasureLedger.reclaim_expired_stage` may be used.

The worker must remain unavailable from user-facing account deletion until production adapter coverage, host supervisor recovery, backup/restore tombstone replay, external destination verification, security review, and exact-head CI are complete.