# Yuki learning lifecycle

## Purpose and boundaries

Yuki's learning subsystem stores bounded, owner-scoped signals that can improve retrieval, recommendations, and future task planning. It is not online foundation-model training. Model-training eligibility is a separate consent flag; no model weights are changed by these workflows.

The current implementation stores structured outcomes and pairwise strategy preferences, not conversation prompts, assistant responses, files, or credentials. Recommendations are advisory and are never automatically applied.

## Consent and owner isolation

- Local learning is disabled until the owner explicitly enables it.
- Model-training eligibility is separate and defaults to disabled.
- Revoking local-learning consent disables collection and erases the owner's learning ledgers.
- The authenticated learning API derives the owner from the session; it does not accept a caller-supplied owner ID.
- The learning service shares the owner's erasure fence with the web launcher composition.
- Low-level store factories are host-internal and must not be exposed as user-facing APIs.

## Reconciliation

Task events are the durable source of truth. The task runtime reconciles bounded pages using a per-owner cursor, stable event identifiers, consent epochs, and idempotent learning writes. It does not execute or retry tasks. The local runtime exposes a bounded one-shot reconciliation worker.

The optional local supervisor can be started by a trusted desktop/local host:

```python
built = build_local_worker_runtime(workspace, provider)
built.start_learning_reconciliation()  # explicit opt-in; never automatic
try:
    run_application()
finally:
    built.close()  # bounded join before provider resources are closed
```

The supervisor runs at a bounded interval, reports aggregate health, backs off after failures, and uses a private SQLite lease to reduce duplicate local supervisors sharing one workspace. The lease is only valid for a single host/volume with reliable SQLite locking. It is not distributed consensus and does not make cross-database writes atomic.

Hosted multi-owner deployments must not reuse this local supervisor. They require a separately designed trusted maintenance principal, owner enumeration, authorization, lease semantics, and explicit host lifecycle integration. No web server starts this background loop automatically.

## Research direction

Long-term improvements to reasoning, memory, planning, creativity, and efficiency should be evaluated with reproducible task benchmarks, privacy controls, human review, and rollback. AGI/ASI remain research ambitions; the current learning subsystem does not establish those capabilities.


### Reconciliation filtering

The reconciler now rejects non-terminal task events before loading task records or resolving owner identity. For terminal events it validates the persisted consent generation, eligibility marker, state version, and owner digest before calling the trusted owner resolver. A digest mismatch is skipped without invoking the resolver; a matching candidate is still verified against the resolver before the learning ledger is written. This reduces unnecessary identity-provider work and prevents unrelated task events or other owners' terminal events from making a given owner's reconciliation depend on an unrelated resolver call. Consent is rechecked at write time using the captured epoch, and the cursor remains unchanged if a required owner resolution or learning write fails.
