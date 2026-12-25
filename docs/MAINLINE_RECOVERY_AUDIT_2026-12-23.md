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


## Follow-up engineering refresh — 2026-12-23 (HEAD `0912e8fbd3b229ef553f3a3d4ca80281ffa4d367`)

### Inference lifecycle source review

Re-read `automation/local_inference_worker.py`, `core/device_resource_reservations.py`, `core/inference_jobs.py`, `api/launcher.py` and the corresponding worker/reservation tests.

Confirmed:
- The worker renews only the exact inference-job lease. It does not carry a reservation ID/fencing generation or renew the resource lease.
- The reservation service has exact owner/device/task/reservation/fence checks and callback-based active/renew/release transitions. Callers must hold the pairing/jobs authority first, then acquire the reservation ledger.
- The launcher constructs the reservation service and expires a bounded batch of stale reservations, but does not inject a reservation-aware worker lifecycle.
- The job operation journal can list a bounded batch of pending reservation operations. No app-owned cross-store reconciler is composed.
- No trusted provider adapter currently binds authenticated provider outcomes to a specific durable operation intent.

Do not add a dispatch shortcut or partial reservation columns. The safe implementation sequence is: trusted adapter/outcome contract; durable coordinator; dual-lease heartbeat and fence checks; terminal release/quarantine; bounded reconciliation; crash/race/restart tests; then gated rollout. Keep dispatch disabled until all are in place.

### Open PR review refresh

Selected draft PRs were rechecked:
- #1606: 272 changed files; broad divergent integration stack. Do not merge wholesale.
- #1595: 41 changed files, including learning reconciliation/supervision candidates. Review individual files and consent/runtime contracts before porting.
- #1608: 6 changed files for OAuth erasure/runtime composition. Narrower scope, but still requires source review and erasure race tests.
- #1492: 8 changed files for specialist profiles/runtime. Mainline already contains a bounded specialist catalog; compare only any genuinely missing tests or integration behavior.
- #1583: 5 changed files for specialist activation. Review the activation/grant boundary independently.
- #1591: 6 changed files for release evidence gate. Mainline already contains a release gate; compare evidence semantics before porting.
- #1602: 15 changed files for quality-gate fixtures and skill metadata. Candidate for test-only selective recovery after exact comparison with current fixtures.

All are drafts; no PR was merged or modified by this review. No branch was deleted.

### Issue tracking

The exact current findings and next implementation boundary were added to issue #576. The issue remains open.

### Exact-head CI

For `0912e8f`, durable workflow store tests completed successfully. The other observed component workflows were queued or in progress; the overall Yuki quality gate was pending. No full-suite or release pass is claimed.


## Follow-up source and test recovery review — 2026-12-23 (mainline)

### Effective container resource discovery

Added two regression tests in `tests/test_effective_container_resources.py`:
- malformed mountinfo plus a mismatched cgroup hierarchy root must not produce a cgroup v2 path;
- a v1 memory controller mounted at a non-root hierarchy maps the process membership relative to that hierarchy root.

Commit: `c404d1014da8e7b1ab389fb64a247a47791a3f76`.

Current resource discovery already handles bounded mountinfo parsing, v1/v2 membership mapping, hierarchy-root-relative paths, escaped mountinfo fields, path containment/symlink checks, fractional CPU millicores, and cgroup memory clamps. The new tests extend edge-case coverage; they do not change runtime behavior.

Issues #570 and #573 were updated with exact source/test evidence. They remain open pending exact-head quality-gate completion; no closure based only on source presence.

### Legacy PR #1602 selective recovery

Directly compared changed-file patches with current main:
- Nested bounded Agent Skills upstream metadata validation from `core/skill_packs.py` is already present on main; the skill-installation tests include nested metadata.
- Specialist worker factory test doubles already accept the current `allow_cloud` argument.
- The corrupt task-file regression in `tests/test_yuki.py` already asserts fail-closed behavior and verifies the source file is not overwritten.
- No whole-PR merge or duplicate port is warranted. Some older test paths in the draft are no longer present under their original names and need mapping to current tests before any further test recovery.

### Legacy PR #1595 learning integration

Already present on current main:
- owner-isolated preference ledger, consent-gated pairwise signals, source-event idempotency, aggregate-only summaries and advisory strategy recommendations;
- per-owner lifecycle locking across consent changes, writes, reads and erasure;
- separate local-learning/model-training consent with a monotonic consent epoch;
- task completion consent snapshots and bounded durable `TaskRuntime.reconcile_learning_events` fenced by authenticated actor, trusted owner resolver, consent generation and cursor.

Not present on current main:
- explicit `LearningReconciliationWorker`, opt-in host supervisor and single-host SQLite maintenance lease. These are candidates for a focused port only after host principal/owner resolver composition, worker service actor, startup/shutdown ordering, lease loss/recovery and explicit opt-in behavior are verified. Do not start background reconciliation based only on an environment flag.

The review findings were recorded on draft PR #1595. No PR was merged or modified, and no branches were deleted.

### Latest CI snapshot

For exact main commit `c404d1014da8e7b1ab389fb64a247a47791a3f76`, the observed workflow results included successful durable workflow store tests, workflow engine safety tests, dependency manifest audit and execution evidence staging tests. Authentication, specialist worker/coordinator, Phase 88/92/93 and native desktop packaging were still running or queued; Yuki quality gates were pending. No complete suite or release pass is claimed.


## Reservation recovery branch re-review — 2026-12-23 (HEAD `75d902d`)

Compared draft PR #1088 / branch `fix/inference-cancel-releases-reservation-20261121` against current main:
- Branch is 289 commits ahead and 1,205 behind; merge base `e808d18b16eef1ce6c6f60233c407a79cb369e36`. It is a divergent historical stack, not a safe merge candidate.
- Its patch contains useful saga invariants: durable intent before touching the reservation ledger; idempotent operations; stale-operation reconciliation; cancellation and completion ordering; exact owner/device/task/fencing tuple checks; device-revocation intent; and crash repair for already-revoked devices.
- Its journal schema stores completion `result_text` in plaintext and predates the current encrypted reservation-operation journal. Do not copy that schema or the implementation wholesale.
- Its proposed reservation ID/fence job columns and claim/renew/completion integration must be redesigned against current encrypted `InferenceJobService` contracts. Main currently has no reservation-bound worker claim result or dual job/reservation heartbeat.
- The current main journal already stores encrypted reservation secrets/completion payloads, operation-bound AAD, hashed original job-lease credentials, idempotent intent, and compare-and-set operation transitions. Keep those invariants.
- A trusted provider outcome adapter, bounded cross-store coordinator/reconciler, exact-fence terminal release, dual-lease renewal/completion fencing and launcher-owned lifecycle are still absent. Reservation-backed dispatch stays disabled.

No PR was merged, changed, or closed. No branch was deleted.

### Exact-head workflow snapshot

For `75d902d719c7dc9aed0430b3cf25c7213a94b2a6`, the latest push workflow query reported successful component runs for workflow engine safety, durable workflow store, authorized task retries, specialist agent coordinator, execution evidence staging, dependency manifest audit, built-in authentication security, capability contract, authorized read-only tools, Phase 83 unified task runtime, Phase 92 approved workspace changes, Phase 85 specialist handler worker, Phase 89 supervised worker recovery, Phase 91 specialist read-tool integration and Phase 93 engineering workflow.

The Yuki quality gate remained pending and Native desktop packages remained in progress. This is not a complete quality-gate or release pass.

### Next safe implementation boundary

Do not create a dispatch shortcut or copy #1088. First design and test a narrow trusted in-process provider adapter contract that binds one-shot outcomes to the exact pending operation and immutable owner/job/device/claim identity. The adapter must not let arbitrary API input or worker-returned dictionaries become provider facts. Then build a bounded coordinator around the existing encrypted journal and reservation ledger callbacks, with explicit saga states and recovery decisions for each crash point. Only then add reservation-bound claims and dual-lease heartbeat, followed by terminal release/quarantine and exact-fence completion. Keep all runtime enablement fail-closed until the acceptance suite passes.


## Provider adapter contract hardening — 2026-12-23

Commits on main:
- `bf335e8dd9541f50613e578c0571bf1743b13f7e` — `fix(agent): validate provider tool-call envelopes`
- `1b270bcf1e63a09dd0f08419761dd897e1da6d1e` — `test(agent): cover malformed provider tool calls`

`providers/agent_adapter.py` now reuses one input validator for normal and streaming adapter paths, bounds provider response text to the agent-loop limit, validates optional finish-reason shape, serializes tool-call proposals as strict finite JSON, applies the existing structured tool protocol parser before returning proposals, and rejects malformed/oversized/duplicate-ID tool-call envelopes before they reach the agent loop. It still does not execute tools; `StructuredToolProtocol` and `GuardedToolRuntime` remain the only execution/authorization path.

Regression coverage added for malformed envelopes, duplicate IDs, invalid call shapes, oversized text, invalid finish-reason values and non-finite JSON arguments.

This is a bounded model/provider boundary improvement, not a trusted provider reservation outcome adapter. It does not close issue #576, authenticate external reservation facts, add cross-store reconciliation or enable reservation-backed dispatch. Exact-head CI must confirm the new tests before claiming pass.


## Streaming provider cleanup recovery — 2026-12-23

Selective branch review:
- Compared `fix/close-agent-streams-on-all-exits` with current `main`. The branch is highly divergent (765 commits ahead and 1,852 behind in the current comparison) and was not merged.
- Its focused regression tests exposed a missing cleanup guarantee in the current agent loop: the mainline stream iterator was closed on cancellation only, not on malformed events, client callback failure, or other exceptions during stream consumption.

Recovered narrowly on main:
- `core/agent_execution_loop.py` now closes the provider stream iterator in a `finally` block on every exit from stream consumption. Cleanup exceptions are suppressed so they cannot replace the original model/stream failure.
- `tests/test_agent_execution_loop.py` now covers iterator cleanup after invalid events and callback failure, and verifies a failing close descriptor does not mask the original error.

This is a focused port of the lifecycle invariant, not a branch merge. The provider adapter separately validates native stream event shapes and final tool-call envelopes. Exact-head CI must pass before treating these changes as verified.


### Upstream provider stream ownership follow-up

- `providers/agent_adapter.py` now closes the provider's underlying iterator when the normalized adapter stream is cancelled/closed, including when the agent loop closes its wrapper generator.
- `tests/test_provider_agent_adapter.py` verifies consumer close propagates to the upstream provider iterator.
- This complements the agent-loop `finally` cleanup: both wrapper and upstream transport lifetimes are now explicitly retired. Exact-head CI remains the verification authority.


## Current-head refresh — 2026-12-23 (HEAD `e3d9ab6198a771d16850d9b6d30437b80570d906`)

### Repository and branch inventory

- Default branch remains `main`; the connected repository grants push/admin permission.
- The branch search was paginated across at least the first two 100-entry pages. The result is a large historical branch inventory, not evidence that every branch has been individually reviewed.
- No branch was merged, deleted, force-updated, or retargeted in this refresh.
- No PR was created, merged, closed, or retargeted.

### Additional PR recovery checks

- **#1427 gate-first host preflight:** the current `core/gate_first_sandbox_executor.py` already invokes the operator-owned preflight from `execute()` before private state creation or Docker contact; it validates an exact report shape and literal booleans. Current tests cover missing/incomplete preflight and reject integer `1` as boolean evidence. The threat model documents that this is not independent attestation. The PR branch is 7 commits ahead and 1,179 behind current main; do not merge it.
- **#1423 CI concurrency:** prior selective recovery is already on main across the 19 workflow files. The PR remains open/unmerged; its historical branch is not a mainline candidate.
- **#1602 quality/test corrections:** prior selective test-contract recovery is recorded above. Nested upstream skill metadata validation is already present on main; do not duplicate it or merge the stale stack.
- **#1595 consent-aware learning:** current main has owner-scoped preference signals, consent epochs, aggregate-only insights and bounded learning-event reconciliation primitives. The missing reconciliation worker/supervisor remains a candidate only after verifying trusted owner resolution, service actor identity, opt-in behavior, maintenance lease loss/recovery and application shutdown ordering.
- **#1608 OAuth erasure and #1583 specialist activation:** remain incomplete vertical slices. Do not wire imports or merge their draft branches until the service/registry, trusted adapters, lifecycle ownership and adversarial acceptance tests exist together.

### Inference reservation lifecycle — current source confirmation

Current `core/inference_jobs.py` already includes:
- an encrypted reservation-operation journal with owner/idempotency binding;
- bounded encrypted reservation-secret and completion-result payloads using operation-bound associated data;
- original job-claim credential hashes for provider-operation intent/outcome correlation;
- compare-and-set operation transitions and bounded pending-operation enumeration;
- cancellation release-intent creation when a known reservation identity and fence exist.

Current `core/device_resource_reservations.py` already provides exact owner/device/task/reservation/fencing-token checks and callback-based active, renew and release operations. Its lock-order contract remains pairing/jobs transaction first, reservation ledger second.

Still absent from current runtime:
- a trusted provider adapter that binds a definitive provider response to one immutable pending operation;
- a bounded coordinator/reconciler that safely spans the separate encrypted job journal and reservation ledger;
- reservation identity/fence in the worker claim lifecycle, dual job/reservation lease heartbeat and exact-fence completion;
- launcher-owned startup/shutdown and recovery composition.

The public journal outcome method's documented trusted-adapter caller contract is not itself cryptographic provider attestation. Do not treat arbitrary API payloads or worker-returned dictionaries as provider facts. Keep reservation-backed inference dispatch disabled; do not claim cross-database atomicity or replay uncertain provider calls.

### Exact-head CI snapshot

For `e3d9ab6198a771d16850d9b6d30437b80570d906`, the push workflow query observed successful runs for workflow engine safety, durable workflow store, execution evidence staging, dependency manifest audit, Phase 82–93 component workflows (including specialist worker/coordinator, authorized read tools, retries and approved workspace changes), and built-in authentication security.

At the time queried:
- Yuki quality gates was pending.
- Native desktop packages was in progress.

The provider streaming adapter/agent-loop cleanup regression tests are part of this head; their exact-head workflow completion must be confirmed separately. Component successes do not establish a complete suite, signed release, or production readiness.

### AGI/ASI-oriented capability boundary

Yuki's measurable near-term evolution path remains consent-controlled owner memory, provenance-aware retrieval, feedback-led strategy selection, bounded planning, evaluated specialist delegation and audited tool execution. Conversation history can improve retrieval and owner-approved preferences without retraining foundation-model weights. AGI/ASI remain research objectives; this repository has no evidence supporting a claim of AGI or ASI capability.

### Next implementation gate

Proceed on the reservation lifecycle only after defining a host-owned trusted provider adapter interface and its correlation/idempotency guarantees. Then implement the bounded saga coordinator, dual-fence worker lifecycle, launcher ownership and crash/race/restart acceptance suite. Keep the dispatch path disabled until all evidence is green. In parallel, recover only self-contained learning and specialist vertical slices whose principal, grant, consent and shutdown contracts can be proven against current main.


## Current-head refresh — 2026-12-23 (HEAD `b4377b4ee327b62a7a9475410e463d62415e91ed`)

### Inference deadline follow-up

- `core/inference_jobs.py` now performs an explicit monotonic deadline check immediately before SQL `COMMIT` in `renew_job_lease`. This makes the intended rollback boundary explicit rather than relying on the connection context manager's implicit commit.
- `tests/test_inference_jobs.py` now rejects boolean, non-finite, non-positive and non-numeric deadline values, alongside the existing SQLite lock-contention test proving that a delayed renewal cannot extend the lease after its deadline.
- Commits: `64db854fe309705df0614463ee44b479d9040d02`, `b4377b4ee327b62a7a9475410e463d62415e91ed`.
- Issue #562 was updated. It remains open for full process lifecycle, cross-platform shutdown and hard wall-clock acceptance.

### Additional historical branch comparisons

The following branches were compared against current `main`; none was merged:

- `learning/preference-feedback-clean`: 1,554 ahead / 1,119 behind. Large, highly divergent stack; recover only individually reviewed, consent- and owner-scoped capabilities.
- `fix/close-agent-streams-on-all-exits`: 765 ahead / 1,865 behind. Existing stream-lifecycle fixes have already been selectively ported; do not merge the branch.
- `security/require-gate-first-host-preflight-v1`: 7 ahead / 1,186 behind. Mainline already has the host preflight contract and tests; no wholesale merge.
- `fix/inference-cancel-releases-reservation-20261121`: 289 ahead / 1,226 behind. Large reservation/API/device-agent changes are not safe to merge as a unit; use the current #576 lifecycle blockers as acceptance criteria.
- `fix/phase143-approval-binding-on-current-main`: 3 ahead / 2,033 behind. Mainline approval architecture is already stronger; no port indicated by this comparison.

### Exact-head CI snapshot

For `b4377b4ee327b62a7a9475410e463d62415e91ed`, observed successful workflow runs include Phase 82 capability contracts, Phase 88 authorized read-only tools, Phase 93 engineering workflow, durable workflow store, dependency manifest audit and execution evidence staging.

At the query time, Yuki quality gates, workflow engine safety, built-in authentication security and native desktop packaging were pending or in progress; Phases 83–85, 89–92 and 91 were also not all complete. This is not a full-suite pass and does not establish release readiness.

### Reservation saga trust boundary reaffirmed

Source inspection confirms that `record_reservation_operation_outcome` accepts a job-lease-bound result under a documented trusted-adapter caller contract. The method itself cannot prove that the supplied reservation identity originated from the provider. Do not expose it as an ordinary user/API mutation or accept arbitrary worker dictionaries as authoritative provider facts. A host-owned adapter must authenticate/correlate the provider response, enforce provider idempotency, and persist the result before a reconciler may acknowledge the journal. Reservation-backed dispatch remains disabled until dual job/reservation lease fencing, bounded recovery, cancellation/revocation race tests and launcher lifecycle ownership are complete.

No PR or branch was created, merged, closed, deleted, force-updated or retargeted in this refresh.


## Mainline refresh — 2026-12-23 (HEAD `f6f6ec68989fd0e32a5792b67c40bdfff4b21633`)

### Exact source and CI refresh

- `main.py` remains a lightweight 56-line dispatcher for terminal, desktop, web/API and CLI. Domain composition stays in runtime modules; no monolithic rewrite is warranted.
- `core/inference_jobs.py` contains the encrypted reservation-operation journal, claim-credential binding, idempotency/CAS transitions and a bounded pending-operation scan.
- `core/device_resource_reservations.py` exposes exact-fence active/renew/release callbacks. The lock order remains pairing/jobs transaction first, reservation ledger second.
- `automation/local_inference_worker.py` still renews only the job lease. `api/launcher.py` constructs the reservation service separately from the inference job service and does not own a reservation-aware coordinator/worker lifecycle.
- The journal's provider-outcome method verifies the original job-claim credential and operation binding, but the method's trusted-adapter caller contract is not provider attestation.

For push workflows associated with this exact head, the latest observed snapshot was:
- Successful: execution evidence staging, durable workflow store, Phases 82, 83, 84, 88, 90, 91, 92 and 93, and dependency manifest audit.
- Pending: built-in authentication security, workflow engine safety, Phase 89 supervised worker recovery, and Yuki quality gates.
- In progress: Phase 85 specialist handler worker and native desktop packages.
- The combined commit-status endpoint returned no status entries. The Actions workflow snapshot is therefore the available evidence; no full-suite or release pass is established.

### Current draft integration review

- PR #1606 remains a 272-file draft on `integration/conversation-erasure-knowledge-dec19`, based on another integration branch. That branch is highly divergent from main (2,756 ahead / 1,120 behind in the comparison performed for this refresh). It is not a safe wholesale merge candidate; review and port individual capabilities only.
- PRs #1610 and #1611 remain stacked draft cloud-consent changes based on integration branches, not main. Their host-injected gateway/principal/policy wiring is useful composition work, but the complete per-invocation authorization envelope, exact prompt/provider/task binding, one-shot grant consumption, logout/revocation handling and direct-provider enforcement still require end-to-end review. Mainline cloud routing remains fail-closed.
- PR #1608 remains a draft composition slice based on the conversation-erasure integration branch. It does not by itself supply the complete OAuth revocation adapter, durable remote revocation receipt and application-owned lifecycle.
- PR #1595 (consent-gated preference learning), #1583 (specialist activation), #1591 (release evidence gate), #1427 (host preflight) and #1423 (CI concurrency) remain open drafts or unmerged PRs. Existing mainline capabilities and branch divergence must be checked before any selective port; no PR state was changed in this refresh.

### Decision

Continue with a narrow host-owned reservation provider adapter contract, durable cross-store saga coordinator/reconciler, dual job/reservation lease fencing, exact-fence terminal release and launcher-owned lifecycle. Add crash/restart and cancellation/completion/revocation race tests before enabling dispatch. Do not claim cross-database atomicity or replay uncertain provider calls. Keep the current dispatch path disabled until these gates pass.

No PR was created, merged, closed, retargeted or deleted. No historical branch was merged, force-updated or deleted.


## CI and branch recovery refresh — 2026-12-24 (HEAD `4642e3dc9e7d7b8f5f9cea9f90ecc18544267c92`)

### Exact-head quality-gate evidence

Workflow: [Yuki quality gates](https://github.com/trivenico/Yuki/actions/runs/51336439821), push run for this exact commit.

Attempt 1 ended with workflow conclusion `failure`. The following completed successfully:
- Installed CLI checks on Python 3.10, 3.11 and 3.12 on Ubuntu and Windows.
- Desktop Qt offscreen smoke on Ubuntu.
- The separate Phase 82–93, specialist worker/coordinator, durable workflow, execution-evidence, dependency-audit, authentication-security and workflow-safety component runs queried for this commit.

The full-suite matrix did not complete. The Python 3.12 Ubuntu job log emitted these test statuses before the runner received a shutdown signal:
- `ERROR`: `test_owner_scoped_job_lifecycle_and_separate_worker_credential`
- `FAIL`: `test_cancel_atomically_journals_encrypted_release_for_known_reservation`
- `ERROR`: `test_claim_bound_reservation_operation_rejects_expired_job_lease`
- `FAIL`: `test_completion_result_is_encrypted_and_redacted_in_operation_journal`
- `FAIL`: `test_concurrent_conflicting_reservation_terminal_transitions_cannot_both_commit`

The runner was shut down before unittest printed its traceback/failure summary. The log therefore identifies suspect tests but does not establish their root causes. The remaining full-suite matrix jobs were cancelled; do not treat this as a complete suite result or infer that all listed test failures share one cause.

Attempt 2 was explicitly started for the failed Python 3.12 Ubuntu full-suite job (job ID `159122499935`). At the time of this audit refresh it was still in progress; no rerun outcome is claimed.

### Focused branch comparisons against current main

- `fix/inference-cancel-releases-reservation-20261121`: 289 ahead / 1,228 behind. Its diff touches inference API/runtime, device agent, pairing, resource reservation and job lifecycle plus large test changes. It remains a useful saga design reference, not a safe wholesale merge.
- `learning/preference-feedback-clean`: 1,554 ahead / 1,121 behind, with a comparison truncated to 300 changed files. Do not merge the stack; review owner/consent-scoped learning worker and lifecycle components individually.
- `fix/quality-gate-skill-and-desktop-contracts`: 1,710 ahead / 1,121 behind. Broad divergent workflow/runtime stack; inspect individual missing fixes only after matching them to current-main CI evidence.
- `integration/activation-gated-provider-health-workers`: 601 ahead / 1,121 behind. Broad specialist catalog, authorization, worker deployment and lifecycle stack; no wholesale merge.

### Immediate verification priorities

1. Retrieve the rerun's complete unittest traceback and fix the first confirmed root cause, not the test names by guesswork.
2. Re-run the focused inference API and reservation-journal tests on the supported Python matrix.
3. Re-run all cancelled full-suite matrix jobs after the root cause is resolved.
4. Keep reservation-backed dispatch disabled until the trusted provider adapter, bounded saga coordinator, dual job/reservation lease fencing, exact-fence terminal release and launcher-owned lifecycle have end-to-end acceptance evidence.

No PR was created, merged, closed or retargeted. No branch was merged, force-updated or deleted in this refresh.


## CI and historical branch refresh — 2026-12-24 (HEAD `012d53f78a3b0f4154ef41127ea6ccab0e09fe19`)

### Quality-gate run 51489931728

Run: https://github.com/trivenico/Yuki/actions/runs/51489931728

The component workflows queried for this exact head completed successfully, including Phases 82–85, 88–93, durable workflow store, workflow engine safety, execution evidence staging, dependency manifest audit, built-in authentication security and native desktop packages.

Installed CLI packaging/first-run checks completed successfully on Python 3.10, 3.11 and 3.12 across Ubuntu and Windows. The Ubuntu desktop Qt offscreen smoke also completed successfully.

The full-suite matrix did not produce an acceptance result:
- Python 3.12 Ubuntu: the unit-test step was cancelled.
- Python 3.11 Ubuntu: the unit-test step was cancelled and the job reported failure.
- Python 3.10 Ubuntu and Python 3.11 Windows were still running at the last successful job snapshot.
- macOS isolated-provider tests were queued.
- The remaining full-suite results were not available in that snapshot.

The Python 3.11 Ubuntu log was retrievable and emitted the following FAIL/ERROR statuses before the runner shutdown signal. The runner stopped before unittest printed the traceback/failure summary, so these are failure indicators, not diagnosed root causes:
- Desktop backup/restore: `test_restore_refuses_to_overwrite_an_existing_profile_key`, `test_backup_and_restore_are_bound_to_live_session`, `test_backup_refuses_to_archive_account_memory_without_account_bound_key_export`, `test_backup_refuses_to_archive_quarantined_legacy_memory`.
- Desktop first-run and memory: `test_cli_bootstrap_desktop_login_and_conversation_survive_reopen`, `test_missing_account_key_does_not_fall_back_to_legacy_default_key`.
- Speech lifecycle: `test_speech_revocation_failure_does_not_close_active_backend`, `test_speech_session_closes_immediately_when_playback_is_idle`, `test_speech_session_is_revoked_but_not_closed_while_playback_is_active`.
- Device pairing/resource reservations: loader error `test_device_pairing_revocation_locks`; `test_capacity_is_bound_to_device_owner_and_device_id`, `test_capacity_is_owner_scoped_to_authenticated_paired_device`, `test_idempotency_key_cannot_change_request_or_owner`, `test_renewal_requires_authenticated_paired_device`, `test_reservation_accounts_for_memory_cpu_and_gpu`, `test_reservation_owner_is_derived_from_authenticated_session`, `test_reservation_secret_cannot_be_used_by_a_different_owner`.
- Resource accounting: `test_malformed_fractional_cpu_values_fail_closed` (subtest `cpu_millicores=4096001`), `test_subcore_workloads_fit_only_within_reported_millicores`, and `test_v1_mountinfo_maps_membership_beneath_non_root_hierarchy`.
- Durable CLI/skills: `test_goal_submit_list_and_run_are_wired_end_to_end`, `test_registered_low_risk_skill_runs_and_only_metadata_is_persisted`, `test_worker_reports_committed_success_if_followup_response_fails`, `test_cli_pinned_github_update_replaces_source_and_returns_to_quarantine`.
- Import errors: `test_execution_receipt_store`, `test_feature_modules`, and `test_gate_first_sandbox_executor`.
- Inference API: `test_owner_scoped_job_lifecycle_and_separate_worker_credential`.

The log ends with a runner shutdown signal and cancellation. No final unittest summary or stack traces were emitted. Do not assume these failures share one cause; investigate each subsystem from a fresh, non-cancelled run. The Actions log endpoint for some cancelled jobs returned no artifact, so no traceback can be reconstructed from those jobs.

### Additional branch comparisons against current main

- `brain/consent-gated-memory-conversation-integration`: 5 commits ahead / 1,122 behind; only four files differ in the compare result. The branch's conversation runtime predates the current mainline `ResourceLifecycle` ownership and shutdown implementation, and its service/test files are older snapshots. Do not merge the branch or replace current files; inspect its exact incremental changes individually if a still-missing consent feature is identified.
- `architecture/canonical-main-entrypoint`: 3 ahead / 1,122 behind, with changes to `main.py`, `pyproject.toml` and CLI packaging tests. Current main already has the lightweight canonical dispatcher; compare only the narrow contract/test changes before considering a port.
- `agents/100-specialist-catalog`: 112 ahead / 1,122 behind and materially diverged, including a 551-change `main.py` modification and broad runtime/catalog changes. Not a safe merge candidate.
- `docs/agentic-intelligence-roadmap-dec19` and `fix/quality-gate-skill-and-desktop-contracts`: 1,717 and 1,710 commits ahead respectively, both 1,122 behind. They contain broad workflow/runtime stacks; recover only individually reviewed changes with a current-main test and security rationale.
- `learning/preference-feedback-clean`: 1,554 ahead / 1,122 behind. Keep selective consent/owner-scoped learning recovery; do not merge the divergent stack.

### Decision

Do not push speculative code changes based only on interrupted test names. Obtain a complete non-cancelled full-suite run and traceback evidence first; then fix confirmed subsystem failures with focused regressions. Maintain the reservation-backed dispatch, hosted specialist execution and other not-yet-integrated high-risk capabilities in fail-closed states until their end-to-end lifecycle and authorization gates pass. Continue to keep `main.py` a lightweight composition entry point rather than copying stale monolithic branch implementations into it.

No PR was created, merged, closed, retargeted or deleted. No historical branch was merged, force-updated or deleted in this refresh.


## Selective security recovery — descriptor-safe workspace reads (2026-12-24)

Recovered the focused workspace filesystem hardening from draft PR #1574 without merging its divergent integration branch.

Code commits:
- `001a41bd7d4f106afd7bf06d0349f2003fc2897c` — descriptor-relative workspace read/list/search implementation.
- `cfa3e1f6134c32010ed2288b45d5241ea1552f2d` — regression tests.

Files changed:
- `automation/authorized_read_tools.py`
- `tests/test_authorized_read_tools.py`

The implementation pins the workspace root descriptor, uses component-by-component no-follow opens, verifies regular single-link files, applies strict bounded JSON validation, bounds directory enumeration and recursive search, counts actual bytes read, and limits search depth to 32. It exposes explicit `close()` with a finalizer fallback. Crucially, mainline correlation IDs and rejection auditing were retained from the newer main implementation instead of copying the draft PR's older audit behavior.

Tests added/extended for symlink-swap races, external hard links, bounded directory enumeration, unsupported-platform fail-closed behavior and maximum search depth. These tests have not yet been observed passing on CI; exact-head Phase 88/91 and full quality-gate evidence is required.

Platform limitation: systems without secure no-follow/dir-fd/scandir support fail closed. This is intentionally not replaced with a weaker path-based fallback. Before hosted activation, every adapter construction site must be confirmed as app-lifecycle-owned and explicitly closed; this change does not enable hosted provider access or bypass manifest activation/grants/audit.

PR #1574 remains open/draft. No PR was merged or closed, and no branch was modified or deleted.


## Exact-mainline follow-up — 2026-12-24 (HEAD `b8fc801da8dfb0620cf9ec512392ddf2248885f7`)

### Workspace security and historical Windows branch

Reviewed `automation/authorized_read_tools.py` and `tests/test_authorized_read_tools.py` on current main, and compared `design/windows-handle-relative-workspace-reader` against it.

- The Windows candidate branch is **2 commits ahead / 1,206 behind** current main, with its only changed file `docs/WINDOWS_HANDLE_RELATIVE_WORKSPACE_READER_DESIGN.md` (175 additions). It contains no Windows reader implementation or tests to port.
- Current main's reader uses pinned root descriptors, `O_NOFOLLOW`, descriptor-relative `open/stat`, descriptor-backed `scandir`, and inode checks. Unsupported platforms fail closed.
- Mainline tests explicitly verify fail-closed behavior when secure descriptor access is unavailable. The positive read/list/search tests are gated on `SECURE_DESCRIPTOR_ACCESS`.
- The recent specialist adapter Windows test correction is now covered by a successful Ubuntu Phase 91 job; its Windows job was still running at this snapshot.
- Do not port the older path-based Windows implementation from the design branch. A Windows backend needs native handle-relative traversal, reparse-point handling, identity checks and race tests before it can be enabled.

### Exact-head workflow snapshot

For commit `b8fc801da8dfb0620cf9ec512392ddf2248885f7`:

- Phase 88 authorized read-only tools: completed successfully.
- Phase 91 specialist read-tool integration: Ubuntu completed successfully; Windows still in progress at the last query.
- Phase 83 unified task runtime: Ubuntu completed successfully; Windows still in progress at the last query.
- Phase 93 engineering workflow: completed successfully.
- Phase 82 capability contract, dependency manifest audit, execution evidence staging, durable workflow store, workflow engine safety, authentication security, approved workspace changes, authorized task retries: completed successfully in the observed run snapshot.
- Specialist coordinator/worker, supervised worker recovery, native desktop packages: still running in the observed snapshot.
- Yuki quality gates: pending; the jobs endpoint returned no job records at query time.

These focused results do not establish a complete test-suite pass or release readiness.

### Inference reservation integration boundary

Re-inspected current `core/inference_jobs.py`, `core/device_resource_reservations.py`, `automation/local_inference_worker.py`, `core/inference_runtime.py` and `api/launcher.py`.

Current main has an encrypted, idempotent reservation-operation journal and outcome-recording API, but the worker still renews only the job lease and launcher still constructs the reservation service separately. There is no composed trusted provider adapter/reconciler/dual-fence lifecycle. The outcome-recording API explicitly relies on a trusted-adapter caller contract; that trust boundary is not itself enforced by the method. Do not expose it to an untrusted API caller or treat a job lease credential as provider attestation.

Issue #576 remains a release blocker. Keep reservation-backed dispatch disabled until the trusted adapter, durable coordinator, dual lease renewal, terminal fencing/release, bounded recovery and crash/race tests are integrated.

### Recovery decision

No code was copied from the Windows design branch because it contains no implementation. No branches were merged or deleted, and no pull requests were created, merged, closed or retargeted. The next safe code change requires a separately reviewed Windows-native handle implementation or a complete, tested vertical slice of the reservation coordinator; neither should be approximated by weakening current security checks.


## Additional historical capability recovery review — 2026-12-24

Reviewed the following branch candidates against current main:

### Consent-gated conversation memory

Branch `brain/consent-gated-memory-conversation-integration` is 5 commits ahead and 1,133 behind main (diverged). Its meaningful behavior is already present on main:

- `ConversationService` accepts an owner-scoped `memory_for_owner` resolver.
- Memory context is resolved only after conversation ownership, version, replay and model checks; idempotent replays and rejected requests do not access memory.
- `ConversationApplicationRuntime` now uses the stronger `ResourceLifecycle` owner and closes the store on startup failure, including `BaseException` cleanup paths.

The branch's remaining service change is explanatory comments and its runtime lifecycle implementation is older/weaker. No code was copied.

### 100-specialist catalog

The `automation/specialist_catalog.py` and `tests/test_specialist_catalog.py` blobs on `agents/100-specialist-catalog` are byte-identical to main. The catalog already defines 100 bounded task-routing profiles across research, coding, testing and reporting; it is not 100 permanently running autonomous model processes. No merge or duplicate file change is needed.

### Specialist intent-routing and main-entrypoint branches

- `agents/brain-specialist-intent-routing`: 118 ahead / 1,133 behind, divergent; broad changes span API, memory, local runtime, provider runtime and `main.py` (including a 533-line deletion from main.py). Not safe to merge wholesale.
- `brain/main-entrypoint-specialist-wiring`: 2 ahead / 1,133 behind and changes only `main.py`; inspect as historical context, not a replacement for the current 56-line canonical dispatcher.
- `architecture/canonical-main-entrypoint`: 3 ahead / 1,133 behind; small launcher/packaging changes still need contract-by-contract comparison before any selective recovery.

### Current recovery conclusion

The memory integration and 100-specialist catalog capabilities are already on main. The larger intent-routing stack remains unproven against current authorization, audit, lifecycle and provider boundaries. Do not add duplicate implementations or restore the old monolithic `main.py`. Preserve the lightweight dispatcher and compose features through their modular application runtimes.

### Intelligence capability framing

The specialist catalog is a set of bounded task profiles, not evidence of AGI or ASI. Continue capability development as measurable engineering outcomes: owner-approved memory retrieval with provenance and erasure; multi-step planning with explicit budgets and checkpoints; evidence-grounded reasoning and calibrated uncertainty; safe tool execution with one-shot grants and audit; offline evaluation for task success, factuality, latency, cost and recovery; and learning from explicit feedback without silently retraining foundation-model weights. Any CUDA/C++, Triton, Rust, JAX, Mojo/MAX or TypeScript component must have a defined interface and measured benefit before adoption.


### Additional specialist, agent-result and memory branch review — 2026-12-24

Reviewed ten more branch candidates and compared their changed-file summaries with current main.

- `feat/agent-result-validation` is 4 ahead / 1,134 behind. Its strict bounded JSON result validator is already present on main. Current main additionally rejects oversized container fan-out before allocating the traversal stack. The branch's tests are older and contain fewer cases than main's current orchestration tests. Do not port its older validator or replace current tests.
- `feat/bounded-parallel-specialist-workers` is 3 ahead / 2,040 behind. Its worker implementation predates current main's per-agent provider preference routing, explicit cloud opt-in, specialist result contract, lease-renewal capability and recovery-race coverage. Main's worker is the stronger baseline; do not copy the branch.
- `feat/catalog-specialist-worker-factory` adds an older catalog/provider wiring helper. Main already has `automation/specialist_worker_factory.py` and a stable capability catalog/worker composition boundary. No duplicate helper should be added without a demonstrated missing contract.
- `feat/catalog-validation-hardening` adds a component catalog candidate; current main's component catalog path is organized differently and this candidate is too far behind for bulk recovery. Reconcile only a specific failing contract if found.
- `feat/collective-memory-vault` adds a cross-owner collective memory vault. Do not adopt it without a fresh privacy threat model covering explicit opt-in, owner/tenant isolation, source provenance, consent withdrawal, erasure propagation, retrieval authorization and poisoning resistance. Personal memory must not become shared by default.
- `feat/companion-role-personalization` adds an older conversation facade and CLI integration. Current main already has role guidance in `ConversationService` and the shared application runtime; avoid duplicate facades.
- `feat/atomic-device-resource-reservations-v2` and `feat/atomic-device-resource-reservations` are broad, stale integration branches. Main already contains the device pairing/agent/resource reservation foundations; issue #576 tracks the remaining inference-worker integration. No wholesale merge.
- `feat/conversation-generation-fencing` and `feat/conversation-data-lifecycle` are older conversation-store/API changes. Current main has since evolved its conversation lease, deletion and lifecycle contracts; compare individual invariants before considering any missing test.

The candidate branch comparisons range from 3 to 2,040 commits behind main. The review did not modify any branch or PR. Current main is the baseline; no candidate above justified a safe code transplant in this pass.


## Engineering increment — independent specialist evaluation — 2026-12-24

### Selective recovery

Reviewed branch `feat/independent-agent-evaluation` (3 commits ahead / 2,006 behind main; three changed files). Recovered only its independent review/quorum capability onto current main, without merging the stale branch.

Added:
- `automation/agent_evaluation.py`: deterministic, bounded review ledger; authenticated host authorization callback; reviewer identity binding; unique reviewer/subject constraints; idempotency digest; bounded rubric scores/findings; reject veto; revision-required and approval quorum; SQLite private-file preparation; fail-closed authorization callback handling; revoked reviewer IDs no longer count toward newly computed consensus.
- `tests/test_agent_evaluation.py`: quorum, veto, revision, low-score, reviewer uniqueness, idempotency conflict, actor spoofing, authorization callback failure, reviewer revocation, persistence, private file permissions and invalid reviewer configuration.
- `docs/AGENT_EVALUATION.md`: immutable evidence subject guidance, host trust boundary, quorum semantics and explicit limitations.

This is a deterministic record-and-quorum primitive, not an AI judge. The host must bind each `subject_id` to an immutable commit/artifact digest and derive actor identity from authenticated application state. The module is not yet wired into release approval or autonomous execution; it does not merge, deploy, grant permissions or establish that reviewers are independent models.

Commits pushed directly to main:
- `08050c4f93b5a9a5cda7bf51847a69e1df65e1a7` — evaluation engine.
- `37528727151de67a13fc1ed7dfbf4b9928ed3992` — regression tests.
- `c1f86953664ce23b7451cba4559f48ced06df70b` — trust-boundary documentation.

### Open integration PR review

Refreshed existing draft PRs; none were merged or closed:

- #1583 specialist activation: branch is based on `integration/event-inbox-on-bounded-desktop-runtime`, not main. Its runtime depends on `automation/agent_catalog.py`, `automation/agent_activation.py` and `automation/agent_health.py`, none of which currently exist on main. The PR changes only five files and does not include those dependencies. The base also carries broader event-inbox/runtime changes. Do not merge this stack without recovering the manifest/catalog API and its full authorization/lifecycle dependency graph.
- #1595 preference learning: draft, 186 commits, 41 files, based on `integration/approval-bound-sandbox-execution-foundation`; not a safe direct merge. Current main has partial owner learning primitives, but consent lifecycle and runtime wiring must be reconciled file by file.
- #1606 erasure/memory/knowledge integration: draft, 1,064 commits and 272 files, based on another integration branch. Keep it as a source of narrowly scoped candidates only; do not merge wholesale.
- #1610 classified cloud consent: draft; existing blocking review notes that per-invocation authenticated Principal, immutable task ID, exact prompt digest and provider destination must be bound together. Keep remote cloud dispatch fail-closed.
- #1611 host cloud-consent composition: draft and stacked on #1610. Its composition does not remove the underlying per-invocation identity/task/prompt/destination binding blocker.
- #1591 release gate, #1427 host preflight and #1423 CI concurrency have prior selective mainline recoveries; no need to re-import older branch versions.
- #1602 quality/fixture corrections are not a wholesale candidate; mainline test contracts are newer in several areas.

### Broader branch scan

Paged branch inventory through the first 500 results and compared additional candidates covering memory intelligence, hybrid retrieval, independent evaluation, deterministic agent routing, live reasoning context, evolution planning, owner memory management, activation control, health-aware routing, inference reservation fencing, central authorization and Agent Skills import. These pages are not the entire repository branch inventory.

The standalone evaluation capability was the only small candidate with a useful, bounded contract that could be recovered without importing its stale runtime stack. Memory and collective-vault branches need stronger tenant/privacy/provenance/erasure review; large routing, activation and inference branches need contract-by-contract porting.

### Exact-head CI snapshot

For `c1f86953664ce23b7451cba4559f48ced06df70b`, GitHub Actions returned 17 workflow runs. At the last query:
- 6 were in progress.
- 9 were queued.
- 2 were pending.
- No completed success/failure conclusions were available.
- The full quality-gates run was pending.
- The combined commit status endpoint returned no status records.

The quality-gate workflow runs `compileall` and `python -m unittest discover -s tests -v`, so the new module and test file are in the full-suite discovery path. No local test execution or passing CI result is claimed.

### Current release boundary

The new review ledger is not wired into a production approval route. The main release blockers remain inference reservation saga integration (#576), secure Windows descriptor-relative workspace access, specialist activation/lifecycle composition, cloud consent invocation binding, full cross-platform CI, clean install/upgrade and backup/restore acceptance. `main.py` remains the lightweight canonical dispatcher.


## Bounded evaluation ledger hardening and Agent Skills parity audit — 2026-12-24

### Evaluation ledger hardening

Follow-up review of the newly recovered `AgentEvaluationEngine` identified that consensus previously materialized every stored review for a subject. Although each active reviewer set was bounded, reviewer identities can change over time, so historical records could grow without a hard per-subject cap.

Fixed on main:
- Added a configurable `max_reviews_per_subject` with a hard ceiling of 256.
- Enforced the cap inside the same `BEGIN IMMEDIATE` transaction as review insertion, preventing concurrent submissions from exceeding it.
- Bounded consensus retrieval to configured limit + 1 and fail closed if pre-existing data exceeds the configured limit.
- Added regression tests for cap enforcement across reviewer registry changes and invalid cap configuration.
- Updated `docs/AGENT_EVALUATION.md`.

Commit: `fd76e1a10ae1359cdcfc9e61d54de141a45a52e4`.

### Agent Skills issue #368 — current mainline parity

Reviewed current CLI, desktop bridge, authenticated catalog facade, owner-scoped catalog and tests against issue #368.

Already present on main:
- CLI external-skill commands: `list`, `show`, `inspect`, `update`, `remove`, `review`, `enable`, `disable`, `revoke`, plus pinned GitHub `add` and compatibility reporting.
- Desktop Skills UI: list/refresh, inspect, add pinned skill, review, update, enable/disable, revoke and remove.
- Both use `data_root()/external_skill_catalog`; desktop catalog mutations revalidate the authenticated session and bind the actor to the authenticated desktop identity.
- Existing tests cover the CLI lifecycle parser, desktop catalog facade, desktop controller bridge, provenance, quarantine, updates, removal and access revocation.

Important remaining identity integration blocker:
- CLI currently derives its catalog owner from `load_or_create_local_owner_id(workspace)`, a local-only identity.
- Desktop derives the catalog owner from the authenticated account's `identity.actor_id`.
- Therefore the storage root is shared, but the owner namespace is not guaranteed to be shared. Do not replace the authenticated desktop actor with the local CLI owner: that would collapse distinct desktop accounts into one skill namespace and weaken tenant isolation.
- Correct completion requires an explicit authenticated CLI identity/session or an owner-approved account-linking mechanism. Until then, CLI and desktop must remain isolated when their owner identities differ.

Additional open acceptance:
- Runtime/dependency compatibility detection needs a complete inventory and cross-platform acceptance.
- Windows/Linux lifecycle tests must exercise pinned source updates, uninstall/tombstones, malformed manifests, duplicate YAML keys and repository pinning on the supported packaging paths.
- Do not mark #368 complete solely because command surfaces exist.

### Branch recovery decision

Compared `feat/skill-inspect-command-mainline` (8 ahead / 2,055 behind). Its `yuki.py` inspect implementation and `tests/test_skill_inspect_command.py` are already byte-identical to current main. No transplant needed.

Reviewed other skill branches:
- `production/phase113-skill-scan-command` and `production/phase114-skill-lifecycle-status`: stale branches; current CLI/catalog lifecycle has more complete owner-scoped external-skill APIs.
- `production/phase117-runtime-skill-registry-bridge`: stale branch includes a broad runtime and legacy `yuki.py` wiring; do not merge wholesale.
- `feat/verified-skill-staging` and `feat/skill-manifest-contract`: substantial execution/approval stack; requires a separate manifest-to-invocation authorization audit before any selective recovery.
- `feature/owner-managed-external-skill-lifecycle-cli`: 312 ahead / 1,140 behind with broad runtime, memory, worker, catalog, knowledge and entrypoint changes; unsafe as a bulk merge.

No skill branch was merged.

### CI status

GitHub returned no push-triggered workflow runs for `fd76e1a10ae1359cdcfc9e61d54de141a45a52e4` at the time of this check, despite the current workflow file declaring a push trigger. No CI pass is claimed. Investigate repository Actions settings/trigger delivery and obtain exact-head Linux/Windows full-suite evidence before treating this increment as verified.


### Evidence subject binding follow-up

A second evaluation-engine review tightened the evidence identity contract:
- Review submission and consensus now require `subject_id` to be a lowercase 64-character SHA-256 digest.
- Mutable branch names and free-form task labels are rejected by the engine, not merely discouraged in documentation.
- Added tests for invalid mutable subjects and updated examples to use digest-shaped subjects.
- Updated `docs/AGENT_EVALUATION.md`.

Commit: `7c3526fcc661dfeae1be777d7cdd7fc6563cff77`.

CI snapshot for the preceding audit commit `ad34952c38eb217ba2a6b6a5bc5a5f87ee8141ae`: workflow engine safety, durable workflow store, capability contract and dependency audit jobs completed successfully; several other component jobs were still in progress; several jobs and the full quality-gates run were cancelled. The follow-up code commit `7c3526f` had no push-triggered workflow runs returned at the time of inspection. Therefore no full-suite or exact-head CI pass is claimed.


CI status clarification after the prior snapshot: all 17 workflow runs associated with `ad34952c38eb217ba2a6b6a5bc5a5f87ee8141ae` have now completed. Five workflows completed successfully (workflow engine safety, durable workflow store, capability contract, dependency audit, approved workspace changes). Several component workflows had successful Ubuntu jobs but cancelled Windows jobs; others were cancelled, including the full `Yuki quality gates` workflow, which returned no job records. This is not a full-suite pass. No push-triggered run was returned for the later code commit `7c3526f` or current audit commit at the time of the final check. Exact-head CI remains unverified.


## Latest engineering pass — 2026-12-24 (code head `d1d26dad572072b1ef3ebe40db97de0750f25714`)

### Specialist evaluation concurrency regression

Added `test_concurrent_submissions_cannot_exceed_subject_review_limit` to `tests/test_agent_evaluation.py`. Three concurrent reviewer submissions race against a two-review subject limit; the expected invariant is exactly two accepted reviews and one bounded rejection. This complements the existing transactional `BEGIN IMMEDIATE` limit enforcement.

Commit: `d1d26dad572072b1ef3ebe40db97de0750f25714`.

### Inference reservation saga: current exact source boundary

Current mainline file inspection:
- `core/inference_jobs.py` includes an encrypted idempotent operation-intent/outcome journal, claim-token hash binding, encrypted reservation secret/completion payloads, CAS terminal transitions, cancellation release-intent enqueue, and a bounded pending-operation scan (1–100).
- `core/device_resource_reservations.py` provides `with_active_reservation`, `renew_active_reservation`, and `release_active_reservation` callbacks. Caller must acquire pairing/jobs transaction first, reservation ledger second. Callback failure rolls back the ledger transaction.
- These primitives do not provide a coordinator. The journal methods do not invoke the reservation service or authenticate a provider adapter; outcome recording is a trusted-caller contract, not cryptographic provider attestation.
- `automation/local_inference_worker.py` renews only the inference job claim. It does not carry a reservation ID/fencing generation and does not renew or validate the resource lease.
- `api/launcher.py` constructs `DeviceResourceReservationService` separately from the encrypted inference-job service. No reservation-aware worker/reconciler is composed into the application lifecycle.
- Therefore reservation-backed dispatch remains disabled. Do not expose low-level outcome recording as an untrusted API operation.

### Historical reservation PR comparison

Compared current main with the two stacked reservation branches:
- #1087 branch `feat/inference-job-reservation-binding-20261121`: 60 commits ahead / 1,252 behind; comparison reports 12 changed files.
- #1088 branch `fix/inference-cancel-releases-reservation-20261121`: 289 ahead / 1,252 behind; comparison reports 12 changed files. It is stacked on #1087 and its full diff includes broad API, device-agent, job-service and test changes.
- Both are divergent from current main. Their historical implementation is useful as a behavioral specification, not as a safe wholesale merge into the current encrypted job schema. No PR/branch operations were performed.

### Other intelligence and skill branches

- `feat/provenance-aware-memory-evidence-ledger`: 7 ahead / 1,894 behind. The candidate has a useful owner-scoped claim/evidence/review model, but its own documentation states storage is not encrypted at rest and reviewer authentication is the caller's responsibility. It is not connected to canonical source deletion/re-indexing or authenticated memory runtime. Do not import it into personal memory until encrypted storage, authenticated review, source lifecycle and erasure propagation are integrated.
- `feat/verified-skill-staging`: 42 ahead / 1,966 behind. Adds a substantial skill execution manifest, approval and staging surface. This requires a separate invocation-grant, sandbox, resource-limit and per-invocation authorization review before selective recovery; no script execution surface was imported.
- `feat/safe-self-evolution-worktrees`: 17 ahead / 2,016 behind. Adds a worktree helper and docs/tests. Requires review of repository path trust, git hook/config isolation, network/credential exposure, command execution boundaries and cleanup/recovery before adoption.
- `feat/unified-frontier-intelligence`: 96 ahead / 2,016 behind and changes a broad provider/worker/verification/workflow surface. Not a safe bulk merge.
- Existing `feat/skill-inspect-command-mainline` inspect implementation was previously confirmed byte-identical to main.

### Exact-head CI snapshot

For code commit `d1d26dad572072b1ef3ebe40db97de0750f25714`, GitHub Actions created 17 push workflow runs. At the latest poll:
- Completed success: dependency manifest audit, workflow engine safety, durable workflow store, capability contract, execution evidence staging.
- In progress: task runtime, specialist read tools, specialist worker, supervised worker recovery, engineering workflow, approved workspace changes, agent coordinator, authentication tests, authorized retries, native desktop packages.
- Pending: full `Yuki quality gates` run (no job records yet).
- No failure result was visible in this snapshot.

This is not a full-suite pass. Await completion of the full Python 3.10/3.11/3.12 Ubuntu and Python 3.11 Windows matrix, plus desktop and macOS focused jobs, before claiming exact-head acceptance.


CI completion update for `d1d26dad572072b1ef3ebe40db97de0750f25714`: the `Yuki quality gates` run (51495464348) completed with conclusion `cancelled` and no job records, so the full suite did not execute to a reportable result. Several focused workflows completed successfully, including both OS jobs for Phase 82, Phase 88, Phase 92, Phase 93, task runtime and authentication security. Other Windows component jobs were cancelled while their paired Ubuntu jobs passed. The native desktop package workflow was cancelled on both OS targets. This does not establish Windows acceptance or a full-suite pass; the concurrent agent-evaluation test has not yet been confirmed by an exact-head quality-gate result.
