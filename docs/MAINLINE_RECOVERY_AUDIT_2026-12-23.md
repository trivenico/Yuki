# Mainline recovery audit — 2026-12-23

## Scope and safety

This audit was performed against `main` at `57c65b18b22647a32f243df4fa0cdb1295d8c716`.
The repository's branch listing returned its first 100 entries; it is not an exhaustive branch inventory. The open-PR listing likewise returned the first 100 entries. No branch was merged, deleted, or force-updated, and no pull request was created.

The canonical launcher remains `main.py`. Keep it a lightweight dispatcher; do not transplant large historical launcher rewrites into it.

## Selected branch comparisons

GitHub compare results against `main`:

| Candidate branch | Ahead | Behind | Result |
|---|---:|---:|---|
| `fix/inference-cancel-releases-reservation-20261121` | 289 | 1,199 | Divergent; specification/reference only |
| `security/private-sqlite-parent-permissions` | 3 | 1,086 | Divergent; compare individual files |
| `integration/restore-bounded-agent-awareness` | 2 | 1,086 | Divergent; compare individual files |
| `agents/100-specialist-catalog` | 112 | 1,092 | Divergent; no branch-head merge |
| `learning/preference-feedback-clean` | 1,554 | 1,092 | Divergent historical stack |
| `intelligence/evidence-catalog-clean` | 1,403 | 1,092 | Divergent historical stack |
| `integration/activation-gated-provider-health-workers` | 601 | 1,092 | Divergent historical stack |
| `integration/canonical-launcher-with-hosted-brain` | 611 | 1,092 | Divergent historical stack |

These counts are not merge recommendations. Do not merge these branch heads into `main`; recover reviewed vertical slices only.

## File-level recovery findings

- The private SQLite path implementation from `security/private-sqlite-parent-permissions` is already present on `main`. Mainline's `core/sqlite_file_security.py` has the same core parent-directory, regular-file, symlink and hard-link protections. Mainline's `tests/test_sqlite_file_security.py` is larger and includes additional coverage (including mocked failure paths and additional sensitive stores). No cherry-pick is needed.
- `core/awareness.py` from `integration/restore-bounded-agent-awareness` is already present on `main` with the same bounded, evidence-based snapshot contract. `core/proactive_awareness.py` on `main` is more hardened than the candidate branch: it adds Unicode/control-character validation for labels. `automation/agent_execution_spec.py` on `main` is also more advanced, with bounded JSON depth/node/string constraints. Do not overwrite these mainline files with older branch versions.
- `fix/inference-cancel-releases-reservation-20261121` remains a behavioral reference only. Its inference job implementation predates the current encrypted payload and operation-journal contracts; importing its large inference/runtime changes wholesale would risk regressing confidentiality and fencing.
- The 100-specialist, learning, intelligence and hosted-Brain branches remain deeply divergent stacks. Their useful ideas must be evaluated against current runtime, consent, approval, audit and launcher boundaries before selective recovery.

## Inference reservation issue #576

The current mainline still has independent job and reservation stores. The job database has an encrypted, bounded reservation-operation journal and a bounded pending-operation scan. The reservation ledger exposes fenced lifecycle operations. However:

1. The local inference worker renews only the job lease; it does not renew a paired reservation lease.
2. The worker does not validate reservation identity and fencing generation before provider execution and completion.
3. There is no trusted provider adapter that authenticates and correlates provider outcomes.
4. There is no bounded app-owned reconciler spanning both stores.
5. Launcher composition does not yet own the full reservation-aware worker/reconciler lifecycle.

Keep reservation-backed dispatch disabled. Do not claim cross-database atomicity, provider attestation, or automatic replay. Next implementation slice must establish a trusted adapter contract and durable coordinator, then integrate dual-fence validation/renewal and crash-point tests before enabling dispatch.

## Exact-head CI snapshot

For exact HEAD `57c65b18b22647a32f243df4fa0cdb1295d8c716`:

Completed successfully:
- Built-in authentication security tests (Ubuntu and Windows jobs).
- Dependency manifest audit.
- Workflow engine safety tests.
- Execution evidence staging tests.
- Durable workflow store tests.
- Phase 82 capability contract gate.
- Phase 83 unified task runtime.
- Phase 84 specialist agent coordinator.
- Phase 85 specialist handler worker.
- Phase 88 authorized read-only tools.
- Phase 89 supervised worker recovery.
- Phase 90 authorized task retries.
- Phase 91 specialist read-tool integration.
- Phase 92 approved workspace changes.
- Phase 93 engineering workflow.

Still pending/in progress at the time of this audit:
- Yuki quality gates (pending).
- Native desktop packages (Windows and Ubuntu jobs in progress).

Focused workflow successes are not a full-suite pass and do not establish release readiness. The desktop packages are unsigned CI bundles, not signed public releases.

## Next engineering sequence

1. Build the trusted provider adapter and correlation/idempotency contract without exposing a dispatch path.
2. Implement the bounded reservation saga coordinator and recovery states.
3. Add dual job/reservation lease heartbeat and exact fencing checks to the worker.
4. Compose the coordinator and worker under launcher-owned lifecycle management.
5. Test reserve/bind/renew/release crash windows, duplicate outcomes, lease loss, cancellation, revocation and completion races.
6. Recover additional learning, specialist and intelligence slices only after file-level compatibility and authorization review.

Everyday learning remains consent-controlled memory, retrieval and strategy improvement; it is not silent foundation-model weight training. AGI/ASI remain research ambitions, not capabilities this repository can currently substantiate.
