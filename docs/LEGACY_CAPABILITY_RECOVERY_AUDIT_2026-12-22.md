# Legacy capability recovery audit — 2026-12-22

Canonical target: `main`. This is a source-selection record, not a merge authorization. No new pull request is required or created by this audit.

## Intelligence assessment (#1593, #1589)

The model-independent intelligence foundation is already present on main:

- `intelligence/status.py` exposes a read-only, secret-filtered status report.
- `intelligence/benchmark_catalog.py` exposes an unscored capability measurement catalog.
- `intelligence/__init__.py` exports both public builders.
- `yuki_cli.py` exposes `python main.py intelligence status` and `python main.py intelligence benchmarks`.
- `tests/test_intelligence_status.py` verifies read-only behavior, bounded metadata, no AGI/ASI claims, and no production-acceptance claim.
- The benchmark catalog defines evidence requirements and keeps every score null until independently reviewed evidence exists.

The current mainline files are newer/different from PR #1593's versions. Do not overwrite them with the older branch. PR #1593 is based on `integration/approval-bound-sandbox-execution-foundation`, not main; inspect for any truly unique additions before closing or superseding it. PR #1589 is also based on a non-main branch and spans many unrelated runtime/provider files. No wholesale merge.

## Consent-aware learning (#1595, #1380, #1388, #1389)

Current main already contains more substantial versions of:

- `learning/consent.py`
- `learning/experience_store.py`
- `learning/preference_store.py`
- `learning/service.py`
- `learning/insight_engine.py`
- `automation/task_runtime.py` (consent capture and outcome reconciliation)

The audited #1595 branch has different, shorter versions of the consent, experience, preference, and service modules; its insight engine is byte-identical to main. Main's versions must not be replaced by the older branch copies. #1595 is based on `integration/approval-bound-sandbox-execution-foundation`, not main, and its API/runtime changes are broad. Selectively review only unique behavior and tests, preserving current main's stronger storage validation, owner scoping, and task-runtime integration.

Learning remains opt-in and owner-scoped. Conversation text is not automatically training consent; no online foundation-model weight updates are authorized by this architecture. Preference/strategy suggestions remain advisory and subordinate to current user instructions and security policy.

## Owner memory and erasure (#1597–#1606)

These PRs are broad, stacked integration work and must be reviewed as a dependency graph. Do not merge #1606 or its ancestors directly to main. Recover only independently testable owner-erasure and backup/index deletion guarantees after comparing current owner-memory services, consent stores, storage composition, and all derived indexes. A successful primary-store delete is not sufficient if embeddings, caches, backups, or pending operations can retain data.

## Specialist worker deployment (#1537 and related)

#1537 is based on `integration/host-worker-process-manager`, not main. It changes inference jobs, pairing, API/runtime composition, device grants, and worker deployment together. Do not merge the 40+ file stack as a unit. Recover the worker lifecycle contract only after reservation-fenced inference is integrated and exact-head CI covers process startup, readiness, cancellation, supervision, restart, and revocation.

## Persistent skill authorization (#1519, #1523 and related)

The optional persistent-review boundary has already been selectively integrated into `core/agent.py` on main. It remains opt-in until canonical application composition injects the same registry-bound runtime across all skill execution surfaces. PR #1523 is based on `feature/owner-managed-external-skill-lifecycle-cli`, not main; inspect only unique startup-composition or activation enforcement behavior. Never bypass the persistent approval runtime or fall back to direct registry execution when configured approval is missing.

## Inference reservation lifecycle (#576, #1087, #1088)

See `docs/INFERENCE_RESERVATION_MAINLINE_RECONCILIATION.md`. Main's encrypted inference payload and AAD contract must be preserved. The #1087/#1088 stack is dependent and its audited candidate job service lacks that encryption contract. Do not replace the main file wholesale. Integrate the journal, fenced state transitions, cancellation, completion, renewal, revocation, and reconciliation into the encrypted service with crash-boundary tests before enabling dispatch.

## Branch and language policy

- Keep `main.py` a small, lazy-loading dispatcher. Domain composition belongs in runtime modules.
- Python remains the authorization and orchestration source of truth.
- TypeScript consumes versioned authenticated API contracts.
- Rust/C++/CUDA/Triton/JAX/Mojo/MAX are optional, measured additions—not mandatory runtimes or independent policy authorities.
- AGI/ASI are research goals, not current capabilities. Measure task success, calibration, memory retrieval/deletion, latency, resource use, robustness, oversight, and human benefit with reproducible evidence.

## Release gate

No feature is production-ready solely because its code or PR exists. Require exact-main CI, clean installation, supported-platform tests, authorization and owner-isolation tests, migrations, backup/restore and erasure drills, operational observability, and documented rollback before release.
