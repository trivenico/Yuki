# Account erasure supervisor step contract

`core.account_erasure_worker.AccountErasureWorker` is a bounded dispatch primitive for a trusted host supervisor. It performs at most one stage per `run_once(owner_id, request_id)` call.

## Guarantees

- Reads the request through the owner-scoped erasure ledger before dispatch.
- Requires the complete, unique stage inventory defined by `ERASURE_STAGES`.
- Selects only the first stage that is not already completed.
- Stops at a blocked stage and returns its reason code; it never skips ahead.
- Stops at an ordinary running stage and reports `awaiting_worker_recovery`; after a first reclaim it reports `awaiting_reclaimed_worker_fence` and `original_worker_fenced=true`, because the replacement worker must also be fenced before the stage is released for retry. It never treats lease expiry as proof that a process stopped and never steals a lease.
- Dispatches exactly one explicit coordinator method. That method's `claim_stage` call remains the authoritative transactional ordering and lease check.
- Public owner-scoped request/status projections intentionally omit worker IDs, lease tokens, and lease expiry timestamps. Trusted supervisor integrations must use the narrowly scoped ledger recovery operations; they must not expose lease credentials through status APIs or logs.
- Rejects unknown stage states, malformed stage inventories, missing adapters and malformed adapter results.
- Reports overall completion only when every required stage is marked completed in the ledger.

## Deliberate non-goals

This module is not a daemon, scheduler, process supervisor, API endpoint, or crash-recovery implementation. It does not create credentials, provision external destination adapters, reclaim abandoned leases, or loop until deletion finishes. A trusted host service must authenticate the owner, construct the coordinator with deployment-approved adapters and a trusted worker identity, invoke one step, persist/monitor the result, and explicitly schedule a later step or retry. A running lease requires a signed supervisor receipt plus an independent host verifier before `AccountErasureLedger.reclaim_expired_stage` may be used. The verifier must authenticate the signed receipt, bind owner, request, stage, worker, lease-token digest and attempt generation, enforce expiry/key-revocation policy, and atomically consume a unique receipt ID/nonce in a trusted replay-resistant evidence store before returning literal `True`. A Boolean verifier that only checks a signature but permits the same receipt to be reused is insufficient. Receipt consumption may be burned if the following ledger compare-and-swap fails; this is intentionally fail-closed, and a new supervisor receipt is required for another attempt. Missing, invalid, expired, mismatched, revoked-key, or replayed receipts leave the lease untouched. The same one-time proof gate applies to replacement-worker release. The repository currently defines this deployment-owned verifier contract; it does not ship the production signer, key registry, replay store, or process-termination adapter.


## Finite-cycle host supervisor

`core.account_erasure_supervisor.AccountErasureSupervisor` is the bounded
host-side orchestration primitive. Deployment composition supplies:

- The same trusted `AccountErasureLedger` used by the coordinator.
- An authenticated owner-ID provider; an absent owner produces an idle no-op.
- A trusted coordinator factory that constructs an `AccountErasureCoordinator`
  for that owner and binds it to the exact same ledger instance.

Each explicit `run_cycle()` lists at most the configured number of that
owner's requests and invokes `AccountErasureWorker.run_once` at most once
per non-completed request. It never loops stages within a request, creates
a daemon, or schedules itself. A later cycle must be triggered by the
deployment's trusted scheduler. Running stages remain waiting for an external
process-fence decision; lease expiry alone is not sufficient to reclaim them.
Failed requests are reported and skipped by default; the host must explicitly set `retry_failed_requests=True` only after applying bounded backoff, operator review, and a retry budget. The cycle lock rejects overlapping runs, and `close()` drains an active cycle
before preventing subsequent runs.

The supervisor is deliberately not composed into the public ASGI request
runtime and is not exposed as an HTTP operation. The deployment must own its
scheduler lifecycle, worker identity, coordinator factory, process-fencing
adapter, and operational alerting. No cloud/provider deletion adapter or
production erasure readiness is implied by this finite-cycle dispatcher.

The worker must remain unavailable from user-facing account deletion until production adapter coverage, host supervisor recovery, backup/restore tombstone replay, external destination verification, security review, and exact-head CI are complete.