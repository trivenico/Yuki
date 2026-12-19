# Yuki orphaned capability audit — 19 December 2026

This audit compares selected open historical pull requests with the current
`integration/conversation-erasure-knowledge-dec19` branch. It records capability
presence, missing integration dependencies, and safe next actions. A file being
present does not prove that its feature is reachable, authorized, or production
ready.

## Current integration baseline

- Active PR: #1606 — owner erasure fences and citation-aware conversation runtime.
- The runtime creates one `ConversationStore` and binds the authenticated
  `OwnerMemoryService`, learning service, and OAuth connection registry to that
  exact owner-work fence where those services are supplied.
- Account-erasure HTTP intake persists an owner-bound request and revokes
  sessions. A trusted deployment supervisor and complete erasure-adapter
  composition are not automatically created by the generic launcher.
- The optional account-erasure scheduler is host-injected and remains off by
  default. This is intentional: the public API must not choose worker identity,
  adapters, or deletion targets.
- Strict production mode currently rejects optional features that have not yet
  been composed with the same central authorization boundary. Do not relax
  those checks to make the UI appear more complete.

## Historical capability reconciliation

| Source PR | Capability | Present on current branch | Remaining work |
|---|---|---|---|
| #1595 | Owner-scoped consent, experience and preference stores, insight analysis, preference recommendations | Core learning service, preference store, insight engine and CLI learning commands are present | Reconcile durable task-event feedback, replay cursor, authenticated feedback/preference API routes, and supervised reconciliation as one tested unit |
| #1595 | Learning reconciliation worker and supervisor | `automation/learning_reconciliation.py`, `automation/learning_reconciliation_supervisor.py`, and `automation/maintenance_lease.py` are absent | Port only after the TaskRuntime reconciliation API, owner-filtered WorkflowRunStore event query, CAS cursor, and exact tests are reconciled |
| #1600 | Owner-scoped OAuth registry, credential vault and erasure service | OAuth erasure service and local registry/vault files are present | Compose the same runtime-owned fence, trusted provider revoker, evidence receipts, and lifecycle adapter; local token deletion alone is not remote revocation |
| #1603 / #1605 | Knowledge Core, guarded tool protocol, citation validation | Knowledge runtime and protocol foundations are present in the integration lineage | Keep host-owned database/workspace trust anchors and central authorization; complete owner-erasure adapter composition and recovery tests |
| #1585 | Approval-bound sandbox execution and evidence staging | Sandbox runtime and supporting foundations are present | Require real isolation backend, host attestation, approval-bound identity, durable evidence and independent security review; host execution is not a sandbox |
| #1578 / #1555 | Provider health, specialist manifests, activation, hosted control plane and audit | Provider health and specialist runtime components are present | Reconcile desktop/API parity, dependency lineage, bounded worker lifecycle, and exact-head full quality gates |
| #1607 | Measurable agentic-intelligence and safe-learning roadmap | Roadmap PR exists separately | Keep research claims evidence-based; do not claim AGI/ASI or continual foundation-model weight updates |

## #1595 learning reconciliation dependency chain

The missing background reconciliation modules are not safe to copy in isolation.
The historical PR's worker calls `TaskRuntime.reconcile_learning_events()`,
which itself depends on additions to:

1. `automation/task_runtime.py`: task feedback validation, a separate trusted
   maintenance authorization callback, content-free event replay and idempotent
   learning writes.
2. `automation/workflow_store.py`: atomic terminal-task feedback, owner-hashed
   event listing, per-owner replay cursors and compare-and-swap cursor advance.
3. `learning/service.py` and the experience/preference stores: source-event
   idempotency and consent/lifecycle serialization.
4. `api/conversations.py`: authenticated feedback and pairwise-preference
   routes with strict payload validation and rating/outcome consistency.
5. `automation/maintenance_lease.py` and the supervisor: explicit host startup,
   single-leader lease, bounded batches, cancellation and graceful shutdown.
6. Regression tests for cursor replay, owner isolation, duplicate events,
   consent revocation races, authorization failure, lease takeover, restart and
   shutdown.

The current integration branch does not expose the required
`TaskRuntime.reconcile_learning_events` method. Therefore the historical
worker/supervisor cannot be enabled yet. The safe sequence is to reconcile the
durable event and cursor primitives first, then the worker, then host lifecycle
composition. Never start a background learning thread from import or generic
launcher construction.

## Integration rules

- Treat old PRs as capability sources, not merge instructions.
- Inspect the exact changed-file diff and parent/base lineage before porting.
- Never overwrite a newer integration file with a historical branch version.
- Keep local preference capture consent separate from offline training/export
  consent. Neither consent setting trains model weights.
- Conversation adaptation should use explicit memory, retrieval, feedback and
  measured evaluation. Any future offline training/export requires provenance,
  privacy screening, immutable data splits, human promotion approval and
  rollback.
- Merge only after exact-head CI, security checks, migrations, clean install,
  recovery and acceptance tests are terminal and green.

## Next engineering sequence

1. Reconcile #1595's durable task-feedback event and owner-scoped replay cursor
   into the current TaskRuntime/WorkflowRunStore without importing its
   unverified background supervisor.
2. Add focused replay/idempotency/owner-isolation tests and run the relevant
   learning, workflow-store and task-runtime workflows.
3. Add the authenticated API routes only after the service and event contracts
   are stable.
4. Compose the bounded worker with explicit trusted host identity, lease
   semantics and lifecycle ownership.
5. Continue account-erasure adapter integration independently; the learning
   reconciliation worker must refuse to process owners whose erasure fence is
   active.
