# Independent Review Evidence Store

## Purpose

automation/review_evidence_store.py provides a narrow owner-scoped byte store for evidence that may be exposed to an independent reviewer. It is separate from DelegationEvidenceVerifier: the verifier checks integrity, while this store enforces access and resolves the exact evidence manifest item.

## Security contract

- Evidence is ingested only as bytes from a trusted application boundary after an owner-authorized source-task lookup confirms the task succeeded.
- The store accepts bounded UTF-8 text only (text/plain, text/markdown, application/json), with a 2 MiB per-artifact limit.
- It never accepts filesystem paths, URLs, shell commands, or caller-selected storage locations.
- References are random opaque identifiers. Rows are owner-scoped and immutable; duplicate owner/task/digest registration is idempotent.
- A read requires the dedicated evidence-read capability and a live callback confirming that the exact reference and expected digest occur in the approved review manifest.
- `has_for_review` checks exact approved reference/digest availability and source-task state using metadata only; it does not load content bytes.\n- Source-task success is rechecked at read time. Stored bytes are rehashed before release.
- Audit records contain actor, action, resource, outcome, and timestamp only; no evidence bytes or digest.
- There is no list, update, or delete API. Retention/deletion must be designed with the owner-data lifecycle before production use.

## Integration boundary

Callbacks must be wired to trusted services, not model output or request-supplied functions. task_state must perform an owner-authorized TaskRuntime.get and return the authoritative state. review_allows_evidence must re-read the owner-scoped proposal, require its approved state, and compare the complete manifest tuple. The review worker must receive only references present in that approved manifest.

This store does not create review tasks, dispatch workers, expose a public API, or mutate mission verification. Those remain separate approval and orchestration steps.

## Validation

tests/test_review_evidence_store.py covers owner isolation, source-task terminal state, manifest allow-listing, exact digest matching, idempotency, metadata-only audit, and input restrictions. Tests were added but have not been run in this environment.
