# Approval Single-Use and Lifecycle Audit

**Review target:** `core/approval_flow.py`, `core/pending_approvals.py`, `core/tool_action_approvals.py`, `core/guarded_approval_executor.py`, `core/one_shot_tool_approval_policy.py`, `core/guarded_tool_runtime.py`, and the associated approval-flow and guarded-executor tests.

**Review basis:** static source review at the PR head recorded for this pass. No production exploit or duplicate execution was demonstrated. No local test suite was run for this pass.

## Executive summary

The reviewed approval lifecycle has meaningful at-most-once controls:

- Persistent pending approvals are bound to creator actor and session hashes, have a bounded TTL, and are consumed inside a SQLite `BEGIN IMMEDIATE` transaction.
- The in-memory fallback removes the pending item while holding its lock.
- A pending approval is consumed before the owner confirmation callback, so concurrent confirmation attempts cannot both proceed with the same pending ID.
- A durable tool grant is bound to canonical action/argument digest, implementation digest, target scope, owner, and session. Grant consumption is also serialized transactionally and deletes a valid grant before dispatch.
- A consumed grant is deliberately not restored after audit failure or uncertain handler outcome. The guarded runtime rechecks session liveness immediately before invoking the handler.
- The coordinator writes `execution_started` before crossing the handler boundary and records `outcome_unknown` when the handler may have performed a side effect before raising. It does not automatically retry an uncertain operation.

No confirmed stale-approval replay, concurrent double-consumption, or automatic retry defect was found in these paths.

## Controls verified

### Pending approval lifecycle

`SQLitePendingApprovalStore.consume()` reads, validates expiry and actor/session hashes, and deletes the pending row within one immediate transaction. A competing consumer waits for the transaction and then observes no row. Wrong-owner/session attempts do not consume a still-valid row. Expired rows are removed. The in-memory coordinator fallback performs identity check and removal under one lock.

### Guarded execution grant

`SQLiteToolApprovalStore.consume()` recomputes the action digest and checks expiry, owner/session hashes, and target scope under an immediate transaction. A valid grant is deleted before returning success. `OneShotToolApprovalPolicy` additionally keeps an instance-local used flag and fails closed if the durable policy audit append fails.

### Retry and uncertain outcome

The coordinator emits `execution_started` before invoking the guarded executor. Handler exceptions become `outcome_unknown`; the guarded runtime itself reports that status when a handler throws after entry. The pending ID is already consumed, and the one-shot grant is not restored, so repeating the same confirmation cannot dispatch the action again. Recovery APIs list unresolved starts and support authenticated reconciliation; reconciliation records a resolution and does not dispatch or authorize a retry.

## Finding: approval-grant consumption is not explicitly correlated to its parent approval in the audit stream

**Severity: P2 – auditability / incident-response integrity (not an execution bypass).**

The coordinator records `requested`, `approved`, `execution_started`, and terminal lifecycle events against the original pending approval ID. Separately, `GuardedApprovalExecutor` creates a fresh one-shot grant ID after confirmation, and `OneShotToolApprovalPolicy` records its grant-consumption `approved` event against that new grant ID. The audit schema hashes these IDs independently and does not persist an explicit parent-pending-ID or execution-intent correlation field on the grant-consumption event.

As a result, an investigator can see the original approval lifecycle and can see a grant-consumption event, but cannot prove from the audit records alone which parent pending approval caused that grant to be issued/consumed. Temporal adjacency is not a safe correlation key under concurrent approvals. This weakens reconstruction of which owner confirmation authorized a particular guarded dispatch, especially when multiple same-tool operations overlap.

This is not evidence that a grant can be replayed or that an unapproved handler can execute. The action digest and owner/session binding still constrain the grant. The gap is in durable provenance and incident reconstruction.

### Recommended remediation

- Introduce a stable, non-secret approval correlation ID carried from pending approval through grant issuance, grant consumption, `execution_started`, and terminal/reconciliation events.
- Store the correlation ID as a first-class audit field included in the event hash; do not overload bearer IDs or rely on timestamps/order.
- Bind the grant record to both the canonical action digest and the parent approval correlation ID.
- Add concurrent integration tests that interleave two approvals for the same tool and prove every grant-consumption and execution event resolves to exactly one parent approval.
- Add restart/recovery tests proving the correlation survives process restart and that an unresolved execution can be reconciled without authorizing a retry.

## Residual considerations

- Pending approval expiry is checked atomically when the pending record is consumed, before the confirmation callback. The grant TTL begins when the executor issues the grant after confirmation. This is a deliberate-looking two-stage lifecycle, but the product should define whether a confirmation interaction that starts just before pending expiry may finish later and still authorize execution. If the intended rule is a hard end-to-end approval deadline, carry the original expiry into the consumed snapshot and recheck it immediately before grant issuance.
- The coordinator's `execution_started` marker precedes grant issuance/consumption. Failures during grant creation or policy audit can therefore produce a conservative `outcome_unknown`/blocked record even if the handler was never entered. This is safe against blind retries but can create false-positive unresolved work; a future lifecycle schema could distinguish `dispatch_preparing`, `grant_consumed`, and `handler_entered`.
- The approval audit hash chain is append-only at the API level and detects accidental/tampered history when verified, but its hash chain is not externally keyed or anchored. That is a separate integrity limitation, not a finding about one-shot grant consumption.

## Disposition

**No code change made in this pass.** The inspected pending and grant stores provide atomic one-time consumption, and the coordinator does not automatically retry ambiguous execution. The audit-correlation gap is documented for remediation before treating the approval trail as sufficient forensic proof of the exact owner approval that authorized each side effect.

