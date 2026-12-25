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


## 22 December branch-head recheck

The following branch comparisons were refreshed against current `main` (`b416fe193ab6b91820dcc92a5a2321aa2c86f616`) during the latest audit. These are divergent source branches, not merge candidates:

| Branch | Ahead | Behind | Changed files | Recovery assessment |
|---|---:|---:|---:|---|
| `feat/agent-lease-renewal-coordination` | 7 | 1,453 | 6 | Small historical task-journal/lease tests; revalidate against current task runtime before porting. |
| `feat/agent-execution-observability` | 25 | 586 | 8 | Agent orchestration/result validation source; inspect against current authorization and result contracts. |
| `feat/agent-result-validation` | 4 | 586 | 4 | Small result-validation delta; inspect tests and current orchestration semantics before recovery. |
| `feat/agent-activation-control-plane` | 348 | 652 | 94 | Large dependent deployment stack; no wholesale merge. |
| `feat/agent-runtime-security` | 28 | 586 | 8 | Overlaps orchestration/result code; reconcile with execution-observability branch before any port. |
| `feat/agentskills-markdown-import` | 19 | 1,470 | 10 | Potential skill-pack/import and upstream license work; preserve license/notice review and current approval boundary. |
| `feat/agent-workforce-registry` | 951 | 1,298 | 207 | Very large divergent runtime/deployment stack; mine isolated capabilities only. |
| `feat/agent-deployment-reconciliation` | 351 | 652 | 95 | Shares a large deployment-control stack with activation-control-plane; no wholesale merge. |
| `feat/agent-capability-orchestrator` | 3 | 1,332 | 3 | Small historical orchestrator delta; check whether current main already supersedes it before recovery. |
| `evolution/guarded-capability-lifecycle-v1` | 11 | 655 | 7 | Potential evolution/learning lifecycle source; preserve consent, approval, audit, and rollback constraints. |

PR #1513 is a separate small candidate: three new modules for declarative execution specs and operational awareness, with no tests or runtime integration in its current diff. Its execution budgets describe requested constraints and do not themselves enforce runtime limits. Its awareness model correctly states that application-state summaries are not consciousness and must remain untrusted context. Add unit, authorization, data-provenance, and task-runtime integration coverage before selectively recovering it.

No branch was merged or deleted, and no PR was created or closed. The ahead/behind counts are snapshots; repeat comparisons before any future cherry-pick because branch heads can move.


## 22 December latest-main CI and implementation checkpoint

The latest mainline HEAD after the preceding audit commits is `08a9dc51815bc038646de02966a2c57a3cdf9167`. Exact-head push CI returned 17 workflow runs: 16 success and 1 pending (`Yuki quality gates`). The combined status endpoint returned no entries. Treat CI as incomplete until that pending workflow completes successfully.

No production code was changed in the two preceding commits; they update audit documentation only. Current worker/provider source still does not provide a hard wall-clock cancellation boundary, and the reservation journal is not integrated into the encrypted inference job service. Keep issue #562 open and keep reservation-backed dispatch disabled.


## 22 December additional branch reconciliation — inference, memory, and evaluation

These branch comparisons were refreshed against current `main` (`57f57a97a0c2810f44d3e587cc1053c5e65a9c88`):

| Branch | Ahead | Behind | Changed files | Decision |
|---|---:|---:|---:|---|
| `feat/inference-job-reservation-binding-20261121` | 60 | 700 | 12 | Reservation saga source only; encrypted journal and current mainline lock/fence contracts need port review. |
| `feat/inference-lease-renewal-after-no-replay-20261121` | 12 | 700 | 6 | Compare claim/retry semantics with current job lease implementation; no wholesale merge. |
| `feat/inference-lease-renewal-main-20261121` | 8 | 700 | 4 | Older overlapping lease implementation; superseded candidates must be checked against main tests. |
| `feat/inference-reservation-lease-fencing-20261121` | 46 | 700 | 12 | Reservation fencing source; dependent and divergent. |
| `feat/local-inference-worker-v2` | 7 | 1,391 | 5 | Worker supervisor and lifecycle source; review bounded process cleanup and no-replay behavior. |
| `feat/heartbeat-resource-capacity-sync` | 36 | 1,413 | 14 | Capacity/heartbeat synchronization source; large dependent integration. |
| `feat/guarded-tool-execution-fencing` | 22 | 1,342 | 11 | Conversation generation/tool fencing source; compare with current conversation cancellation and authorization contracts. |
| `feat/isolated-agent-worker` | 32 | 593 | 11 | Isolated execution threat-model and orchestration source; inspect current sandbox and task boundaries. |
| `feat/durable-agent-task-journal` | 4 | 1,460 | 3 | Small journal candidate; current durable workflow store may supersede it. |
| `feat/hybrid-memory-retrieval` | 10 | 1,464 | 7 | Hybrid lexical/embedding retrieval candidate; main lacks these exact paths. ACL-before-embedding and owner scoping are promising, but persistent storage/SQLite hardening and memory erasure integration must be reviewed before porting. |
| `feat/first-party-yuki-model-registry` | 4 | 1,339 | 3 | Selectively recovered as `core/model_registry.py`, its tests, and provenance/runtime documentation. The registry is not yet connected to model loading and does not verify publisher signatures. |
| `feat/independent-agent-evaluation` | 3 | 1,464 | 3 | Independent review/quorum engine candidate; requires private SQLite path/sidecar security and integration with authenticated specialist identities before porting. |

PR #1593 (intelligence assessment/ASI research catalog) and PR #1595 (consent-gated owner preference learning) remain draft and target an intermediate integration base, not `main`; both were reported non-mergeable in the latest PR fetch. The mainline already contains model-independent intelligence status/benchmark foundations and more advanced consent-aware learning components. Recover only demonstrably missing tests, evaluation definitions, or documentation; do not replace the more advanced mainline learning service with the older PR implementation.

No PR was created, merged, or closed, and no branch was deleted. All branch counts are point-in-time comparisons; rerun before any future selective port.


## 22 December correction — current mainline HEAD

Current main is `d921538449c2c8f230e82f57b24c08c9d5fc2b26`. The branch comparison counts in the preceding section were measured against `57f57a97a0c2810f44d3e587cc1053c5e65a9c88`; the two later commits changed only audit documentation. A push-event query for current HEAD returned 17 workflows (14 queued, 3 pending, none completed at query time). No combined status entries were reported. Do not interpret this as a passing CI result.


## 22 December correction — hybrid memory and specialist evaluation follow-up

The current `main` comparison baseline for this pass is `43570d7acdbdc1011aa4cdd06d5030986d8519e5` before the evaluation hardening commits below. Rechecked branch results:

| Branch | Ahead | Behind | Decision |
|---|---:|---:|---|
| `feat/hybrid-memory-retrieval` | 10 | 1,472 | Do not merge wholesale. Seven added files provide a candidate collective vault and hybrid retriever, but the vault bypasses `core.sqlite_file_security.prepare_private_sqlite_path`, leaves the SQLite parent/sidecars without the mainline private-path contract, and implements forget as a soft delete while retaining record content and all historical versions. It is not a production erasure implementation. |
| `fix/agent-loop-preflight-deadline` | 667 | 1,347 | Too divergent for merge. Inspect narrowly for deadline logic and tests only. |
| `fix/ollama-shared-firewall-transport` | 924 | 1,347 | Too divergent for merge. Inspect transport changes and cancellation guarantees as isolated candidates only. |
| `fix/close-agent-streams-on-all-exits` | 765 | 1,347 | Too divergent for merge. Inspect resource cleanup paths and tests only. |
| `feat/inference-lease-renewal-after-no-replay-20261121` | 12 | 708 | Candidate lease logic requires exact comparison with current fencing and no-replay semantics. |
| `feat/local-inference-worker-v2` | 7 | 1,399 | Supervisor candidate requires bounded process lifecycle and platform cleanup proof. |
| `feat/inference-job-reservation-binding-20261121` | 60 | 708 | Do not merge; encrypted journal and dual lease/fence integration remain blockers. |

### Hybrid-memory source audit

The older branch's retriever applies scope authorization before invoking its injected embedding provider, validates vector dimensions and finite values, and bounds query/candidate/vector sizes. Those are useful design properties. However, its vault is not safe to copy as-is:
- Database creation uses ordinary `sqlite3.connect` without the shared mainline private-path helper.
- Parent-directory ownership/mode, symlink/hard-link handling, and SQLite WAL/SHM sidecar protection are not established.
- `forget()` only sets `deleted_at`; content remains in the primary row and version history. This is not owner erasure or cryptographic deletion.
- The branch documents that it does not replace or integrate the existing consent-aware `OwnerLearningService`, preference/experience stores, or current memory stores.
- Import processes records one by one rather than as one bounded atomic import transaction, and imported records are assigned new IDs without preserving source history.

Decision: keep the retrieval approach as a design reference, but do not copy the vault into main until it is rebuilt on current owner-scoped consent, lifecycle-lock, erasure, encryption/retention, and private-storage contracts. A new memory store must not become a parallel ungoverned source of truth.

### Specialist evaluation hardening on main

The selectively recovered `automation/agent_evaluation.py` now rejects an approval quorum when reviewers score different rubric dimensions. Without this, a quorum could compare incomplete, incomparable scoring schemes and still approve. Regression coverage and the documented policy were updated. The engine remains unconnected to deployment authority and has not been claimed as semantically independent or production release approval.

No PR was created, merged, or closed, and no branch was deleted. The very large divergent inference branches remain reference sources only.


## 22 December engineering checkpoint — inference deadlines and outstanding integration

### Hard inference deadline remains open

A fresh mainline inspection confirms the exact remaining #562 defect:
- `LocalInferenceWorker._call_with_heartbeat()` starts a daemon heartbeat thread and invokes the provider operation synchronously on the calling thread.
- The monotonic deadline is checked only after the operation returns. Lease renewal stops at the deadline, and late results are not published, but `run_once()` itself can remain blocked.
- `OllamaProvider` uses synchronous `urllib` reads. The configured timeout is a socket-operation/inactivity timeout, not a guaranteed total wall-clock deadline. A continuously trickling response can therefore keep the operation alive beyond the intended deadline.
- Existing worker tests cover heartbeat renewal, lease loss, stale claims, cancellation races and result suppression, but do not prove a permanently blocked or continuously trickling provider can be terminated with bounded cleanup.

No speculative thread-kill or unbounded helper-thread workaround was added. A safe fix requires a genuinely cancellable transport or a bounded isolated execution boundary with explicit process lifecycle, IPC/response caps, concurrency limits, cleanup tests on supported operating systems, and strict no-replay behavior for uncertain provider completion. Issue #562 remains open.

### Current integration PRs remain separate review tracks

The following drafts are still open and must not be treated as merged capabilities:
- #1498 — shared Brain/conversation runtime composition.
- #1512 and #1519 — persistent skill review enforcement; one authoritative invocation boundary and full revocation/registry-race tests are required.
- #1513 — bounded agent execution specs and operational awareness; specs are not execution grants and awareness is not consciousness.
- #1593 — evidence-based intelligence assessment and ASI research catalog; measurement foundation only, not an AGI/ASI claim.
- #1595 and #1606 — consent-aware learning and owner erasure; reconcile against current mainline consent epochs, owner lifecycle fences and all storage surfaces.
- #1610 — request-bound classified cloud consent; keep cloud routing disabled unless request-bound authorization and audited revocation are fully composed.
- #1088 — reservation/job binding; encrypted operation journal and coordinated job/reservation fencing remain required.

No PR was merged or closed during this pass. No new PR was created.

### CI observation

For commit `212147265ada834788862a02d13f6f7c36fbb0ee`, the observed push workflow set contained 17 runs: 11 completed successfully, 2 pending, 1 in progress, and 3 completed with non-success conclusions. The workflow set still had pending/in-progress work, so the commit was not fully CI-verified at observation time. The new evaluation regression test was confirmed present in the mainline file, but it was not independently run in this environment.


## Latest follow-up — current branch divergence and CI snapshot

A fresh main comparison against the prior audit checkpoint 8000c2b407b7208dc3e2f1056f7aa5387a5b377e reports identical refs (no unrecorded mainline commits at the time of comparison).

| Candidate branch | Ahead of main | Behind main | Recovery decision |
|---|---:|---:|---|
| fix/agent-loop-preflight-deadline | 667 | 1,352 | Reject wholesale merge; very broad API/runtime/OAuth/tooling divergence. |
| fix/ollama-shared-firewall-transport | 924 | 1,352 | Reject wholesale merge; inspect only a narrow transport primitive if its security and deadline tests can be isolated. |
| fix/close-agent-streams-on-all-exits | 765 | 1,352 | Reject wholesale merge; stream cleanup candidate is entangled with broad runtime changes. |
| feat/hybrid-memory-retrieval | 10 | 1,477 | Keep as design reference only; vault fails current private storage and erasure requirements. |
| feat/inference-job-reservation-binding-20261121 | 60 | 713 | Keep as saga/fencing reference only; encrypted operation journal and dual-lease lifecycle are not satisfied. |

The consent/erasure branch names previously referenced are not present under those exact names in the current branch search; the corresponding open PRs remain the authoritative review surfaces. Do not infer that missing branch names mean the PR work is merged.

### Current Actions snapshot for 8000c2b407b7208dc3e2f1056f7aa5387a5b377e

The push workflow query returned 17 jobs/runs: 10 completed successfully, 6 in progress, and 1 pending. The quality-gates workflow was pending. This is not a completed green CI result; no local test suite was run in this GitHub-only pass.

Issue #562 remains open with its acceptance criteria unchanged. Current mainline proves lease heartbeat and late-result suppression, but not bounded return from a provider that blocks or continuously trickles data. No implementation was added that would pretend to solve this without a cancellable transport/process boundary.

The canonical main.py remains a lazy dispatcher; no direct eager imports or all-modules wiring were added. Feature composition must stay in trusted runtime factories, preserving safe import and optional-dependency behavior.


## Follow-up: Ollama transport branch technical review (22 Dec 2026)

The candidate `fix/ollama-shared-firewall-transport` contains useful security primitives: DNS-pinned HTTPS connections, shared `NetworkFirewall` authorization, explicit host allow-lists, redirect rejection, and loopback-only HTTP transport for local Ollama. Its pinned HTTPS transport also applies a monotonic deadline and reduces the socket timeout to the remaining time before each response read.

This candidate does **not** solve issue #562's hard wall-clock return bound. Socket timeouts are inactivity timeouts; a peer that continuously trickles bytes can keep a blocking read active beyond the overall deadline. The monotonic check executes only after that read returns. It also does not provide a killable, resource-capped execution boundary for a provider operation that never returns. The branch is 924 commits ahead and 1,352 behind main, so wholesale merge is rejected. Security primitives may be ported selectively after current-main compatibility and firewall regression review; the deadline claim must not be accepted without trickle/blocked-provider termination and cleanup tests.

A corresponding technical review comment was added to issue #562. The issue remains open.


## Follow-up: owner memory and erasure lifecycle reconciliation (22 Dec 2026)

A targeted review of current `main` confirms that `learning.service.OwnerLearningService` already serializes consent transitions and learning writes with a per-owner `.lifecycle` lock, maintains a consent epoch, revokes before deleting learning/preference ledgers, and rejects stale task events when the caller supplies the captured epoch.

The separate companion-memory path is not yet governed by that same lifecycle. `core/owner_memory_service.py` checks consent and then writes to its own `MemoryStore`; `set_enabled(..., False)` only changes the consent flag and does not erase existing entries. There is no shared per-owner lifecycle lock around the consent check and `remember()` write, so concurrent revocation can race with a write. `OwnerLearningService.delete_owner()` erases its learning/preference stores but does not coordinate the separate companion memory namespace, encrypted-memory keyring entries, or backup/export artifacts.

A focused review comment was added to PR #1606 requesting one owner-scoped erasure authority, epoch fencing at every write boundary, revoke-before-cleanup, retry/restart reconciliation, and explicit handling of encrypted keys and backup artifacts. PR #1606 remains open; no merge was performed. Account erasure must not be represented as complete until every registered store and artifact reaches a verified terminal state.
