# Mainline capability reconciliation — 22 December 2026

This note records a fresh comparison of selected open capability PRs against the
canonical `main` branch. Presence of a file or passing focused workflow does
not establish end-to-end reachability, authorization, operational readiness, or
production acceptance.

## Canonical entrypoint

- `main.py` remains the lightweight dispatcher for CLI, web, desktop, and
  terminal surfaces. Keep domain composition in runtime modules; do not turn
  `main.py` into a monolith.
- Verified mainline `main.py` blob: `17d4366089cafb1153a5b55eebe8a3f497bed9c4`.

## Recovered capabilities already represented on main

### PR #1492 — 100 bounded specialist profiles

- `automation/specialist_catalog.py` exists on main with blob
  `3bf0d457f2dadcbcf9ea971b9f38871b80ef1e57`, matching the reviewed PR
  candidate.
- `tests/test_specialist_catalog.py` exists on main.
- `automation/local_worker_runtime.py` composes the specialist catalog into
  the existing coordinator/worker runtime.
- `yuki_cli.py` exposes the read-only `agents catalog list` command.
- This is a catalog of bounded profiles, not 100 permanently running agents.
  The PR's core catalog capability is therefore already represented on main;
  do not duplicate it or import the PR wholesale. Verify current CLI and worker
  tests before considering the PR for closure; no PR state was changed.

### PRs #1380 and #1388 — consent-aware learning

- `learning/experience_store.py` exists on main with schema version 2 and
  privacy-minimizing structured task-outcome records.
- `automation/task_runtime.py` contains durable learning-consent capture and
  `reconcile_learning_events`.
- The remaining work is to verify the end-to-end composition of consent
  issuance/revocation, task outcome capture, idempotent experience writes,
  owner erasure fencing, and any replay worker lifecycle. Do not infer that
  foundation-model training occurs: this is owner-controlled memory/strategy
  learning, not automatic weight updates.

### PR #1519 — approved skill execution

- `core/approved_skill_runtime.py` exists on main.
- File presence alone does not prove that every CLI, desktop, web, hosted
  specialist, and task-worker invocation passes through this approval boundary.
  Audit all execution entrypoints and exact shared approval/audit dependencies
  before calling this integrated.

## High-risk integration still not recovered to main

### PR #1606 — owner erasure, reservations, learning and runtime integration

- Open draft, head at review time:
  `96eacbaa6c8d3a213689472cc05d0b3edcfd6700`.
- The branch contains substantial reservation-aware inference, worker lease
  renewal, owner-erasure fencing, learning reconciliation, device heartbeat and
  cloud-consent work.
- It is a 1,064-commit, 272-file integration with 42,068 additions and 971
  deletions. Its exact-head Yuki quality-gates workflow failed. Many focused
  workflows passed, including specialist, skill activation, owner-memory,
  inference encryption, device revocation, cloud consent, storage routing and
  workflow-engine checks. The learning workflow was cancelled. These results
  do not certify the full branch.
- Do not merge this stack wholesale. Extract independently testable slices,
  preserve the encrypted inference schema and owner authorization fences, and
  rerun exact-head CI after every reconciliation.

### PR #1088 — reservation cancellation

- Remains a draft stacked on an older inference-reservation base.
- Compare its unique lifecycle behavior against the newer #1606 implementation
  and current main before porting. Do not copy older plaintext payload handling
  or bypass current encryption/AAD contracts.

## Current verified mainline CI snapshot

For commit `3a53e84854669c23edcd879ab640db4be5e2357e`, a later push-workflow
refresh showed 11 completed focused successes: dependency manifest audit,
workflow engine safety, execution evidence staging, Phase 88 read-only tools,
Phase 90 task retries, Phase 91 specialist read-tool integration, Phase 83 task
runtime, Phase 84 specialist coordinator, Phase 85 specialist handler worker,
Phase 89 supervised worker recovery, and Phase 93 engineering workflow.
Native desktop packages remained in progress. Five runs were cancelled:
Yuki quality gates, durable workflow store, built-in authentication, approved
workspace changes, and Phase 82 capability contract gate.

This is not a full CI pass. In particular, Yuki quality gates did not complete
successfully on this source commit. The documentation-only reconciliation
commit does not itself have a workflow run. The latest strict-audit commits
must be tested on their exact heads; empty combined-status responses are not
evidence of success.

## Next safe sequence

1. Run exact-head checks for current main and fix any failures before adding more
   features.
2. Complete durable reservation operation journal/recovery, dual fencing,
   cancellation/release, and worker heartbeat integration in small testable
   units.
3. Compose consent-aware learning with the exact owner erasure fence and
   bounded supervised lifecycle.
4. Audit approved-skill enforcement across every runtime entrypoint.
5. Complete clean-install, upgrade, backup/restore, cross-platform, security,
   observability, and release acceptance gates.

## Engineering policy

- Python remains the canonical orchestration layer; TypeScript remains the UI
  layer.
- Add Rust, CUDA/C++, Triton, JAX, Mojo/MAX only after representative profiling
  demonstrates a material benefit and a tested fallback exists.
- Conversation-driven adaptation means explicit-feedback learning, owner-scoped
  memory, retrieval and strategy evaluation. Do not silently train foundation
  model weights or claim AGI/ASI as achieved capabilities.
- No new PR, merge, branch deletion, or draft closure is implied by this audit.


## Follow-up reservation factory comparison — current main vs legacy stacks

A direct source comparison on 22 Dec 2026 found a more specific integration blocker:

- Main `core/inference_runtime.py` still composes
  `ChunkedInferencePayloadCipher(AESGCMCredentialCipher(...))` and calls
  `InferenceJobService` without a reservation service.
- Main `api/launcher.py` creates `inference_jobs` before constructing
  `DeviceResourceReservationService`; the latter is currently injected into
  `DeviceAgentService`, not the inference-job service.
- Main `core/inference_jobs.py` currently has no reservation-service constructor
  parameter, no reservation intent/outbox tables, and no reservation-aware
  create/cancel/complete/renew/reconcile methods.
- PR #1606's branch does contain a reservation-aware service and factory, but
  its current `core/inference_runtime.py` replaces the mainline chunked payload
  cipher wrapper with direct `AESGCMCredentialCipher` and a different
  plaintext-size contract. Its base is
  `fix/knowledge-runtime-protocol-contracts-dec19`, not `main`, and it is a
  large draft stack. Copying its files wholesale would risk regressing the
  mainline encrypted-storage contract.
- PR #1088 is a 229-commit draft based on
  `feat/inference-job-reservation-binding-20261121`, not `main`. Its extensive
  reservation saga is useful design/test evidence, but it cannot be merged
  directly into the current schema without a deliberate port.

Therefore the next code change must be a compatibility-preserving port, not a
launcher-only argument reorder. Required sequence: preserve the chunked cipher
and AAD contract; add reservation binding and durable intent/outbox schema to
the current job service; implement create/bind/reconcile/cancel/complete/renew
with exact reservation fencing and the pairing/jobs DB → reservation ledger
lock order; then compose the exact same ledger instance into the encrypted job
factory and launcher. Add restart/crash/race tests before enabling dispatch.


## Local inference worker lease renewal — 22 Dec 2026

- Main now renews the exact authenticated inference-job lease while a bounded
  Ollama generation call is active. A single daemon heartbeat thread is scoped
  to the call, uses the original claim token, and is stopped under a lock before
  result publication.
- The heartbeat has a hard deadline of provider timeout plus a small grace
  interval. If renewal fails or the deadline is exceeded, the worker discards
  the provider result and leaves the claim fenced to expire; it does not publish
  a late result or automatically replay the work.
- Added regressions for successful heartbeat renewal with the exact same claim
  token, discarding output after renewal failure, and rejecting a renewal response
  that identifies a different job/claim.
- This renews only the job lease. It does **not** renew a resource reservation:
  main's inference job service is not yet reservation-bound. Issue #576 and the
  reservation saga remain open.
- Exact-head CI for the worker change has not yet returned any workflow runs;
  no local test execution or passing CI is claimed.


## Specialist activation / health integration review — 22 Dec 2026

- Main contains `automation/local_worker_runtime.py` and
  `core/local_brain_application_runtime.py`, but the reviewed mainline paths
  do not yet contain `automation/agent_activation.py`,
  `automation/agent_health.py`, `automation/provider_health.py`, or
  `automation/hosted_specialist_runtime.py`.
- PR #1583 is a small five-file integration candidate that wires an approved
  activation registry and shared agent/provider health stores into local and
  hosted specialist runtimes. However, its base is
  `integration/event-inbox-on-bounded-desktop-runtime`, not `main`, and its
  patch depends on the absent modules above. It cannot be applied as a
  self-contained five-file patch.
- PR #1577 is the preceding canonical-launcher/hosted-Brain composition stack
  (27 commits, 14 files) and currently reports non-mergeable. PR #1498 remains a
  953-commit shared-runtime stack on a non-main base. Do not import these stacks
  wholesale.
- Safe recovery requires porting and reviewing the activation/health stores
  first, then composing the exact same store instances into local worker and
  hosted runtime builders, then testing approval revocation, inactive-agent
  rejection, provider-switch consistency, stale health, and restart behavior.


Latest worker heartbeat commits: `a66b03b`, `7b49e28`, `b93fca3`, `96f99a8`, `d556e93`, `611317d`. The test suite changes are committed but have not yet been independently executed in this environment; rely on exact-head CI only after it completes.


## Follow-up correction: heartbeat call-path regression — 22 Dec 2026

A post-commit source audit found that an earlier edit had accidentally placed
the provider call behind a recursive call to the heartbeat helper, while
`run_once` still invoked the provider directly. The previous heartbeat
implementation therefore was not correctly connected to the generation path.
This was corrected on main:

- `fb2416a` routes `run_once` through the heartbeat helper and calls the
  provider exactly once inside that helper.
- `cb730ac` makes lease loss take precedence over provider exceptions and
  fences output if the heartbeat thread fails to stop within its bounded join.
- `9fe1482` adds a regression where lease renewal fails while the provider
  also raises; the expected outcome is `lease_lost`, not a terminal inference
  failure or a published result.
- Latest source verification confirms the helper contains the direct provider
  call, `run_once` invokes the helper, and the test file contains 14 tests.

The exact-head Actions runs for `9fe1482` were queued/pending at the time of
this check. No test pass is claimed until those workflows complete.


## Follow-up source and branch audit — current Actions snapshot

A second review of the live main source and focused branch inventory confirms:

- `core/agent.py` still does not accept or call `ApprovedSkillRuntime`. The
  current mainline `core/approved_skill_runtime.py` is a guarded facade, but
  its presence alone does not establish universal enforcement. PR #1519's
  proposed agent-boundary wiring is stacked on
  `security/require-persistent-skill-approval`, not directly on main. It
  should be recovered only after the active CLI/web/desktop/worker skill
  execution paths are mapped and covered by authorization tests.
- Main's task runtime and experience store already contain consent-generation
  capture, reconciliation, and schema-v2 structured learning signals. PR #1388
  is stacked on PR #1380's separate learning branch; do not replace the current
  main schema with its older ledger integration.
- The branch inventory exposes several reservation lifecycle candidates
  (`feat/inference-job-reservation-binding-20261121`,
  `feat/inference-reservation-lease-fencing-20261121`,
  `feat/reservation-pairing-lock-integration-20261121`,
  `fix/inference-cancel-releases-reservation-20261121`) and separate learning
  and erasure branches. They are candidate source material, not proof of
  mergeability or production readiness.
- No PR or branch state was changed during this audit.

Actions snapshot for documentation head `bbfd59f`: 11 focused workflows have
completed successfully; specialist handler worker, supervised worker recovery,
and native desktop packages are still running; Yuki quality gates remain
queued. Earlier runs attached to code head `9fe1482` were cancelled when newer
pushes superseded them. Therefore the new inference heartbeat tests still do
not have a completed exact-head CI result, and no complete CI pass is claimed.


## Latest heartbeat hardening and Actions refresh — 2026-12-22

- `a1601f5` adds `math.isfinite` validation for configured heartbeat
  intervals. This closes the NaN comparison hole: NaN is neither <= 0 nor
  >= the lease bound, so range checks alone would accept it.
- `a5c5cf7` adds `test_heartbeat_interval_rejects_nan`. The current
  `tests/test_local_inference_worker.py` contains 15 test methods (source
  count); no local test execution is claimed.
- Exact-head Actions for `a5c5cf7`: 15 focused workflows have completed
  successfully, including authentication, dependency audit, workflow safety,
  durable workflow store, execution evidence, specialist worker, supervised
  recovery, authorized task retry/read tools, and Phases 82–93. Native desktop
  packages remain in progress and Yuki quality gates remain pending. This is
  not a complete CI pass or release certification.
- PR #1088's reservation patch adds a durable
  `inference_reservation_operations` journal and lifecycle methods to the
  inference-job service, plus extensive API/job tests. Its base remains
  `feat/inference-job-reservation-binding-20261121`, not main. PR #1606 carries
  a broader, different reservation/erasure/consent integration stack. Neither
  is safe to merge wholesale: porting must reconcile their schema migrations,
  transaction callbacks, lock order, ciphertext/AAD compatibility, cancellation
  races, revocation fencing, and startup recovery against current main.
- PR #1598's account-erasure work is a 64-file stacked draft based on
  `integration/approval-bound-sandbox-execution-foundation`; PRs #1610 and
  #1611 are stacked on the #1606 conversation-erasure branch. They remain
  candidates for staged compatibility review, not merge-ready mainline changes.


## Live repository refresh — 2026-12-22 (main `e30848b`)

### Runtime integration findings

- The canonical `main.py` dispatcher is still lightweight and routes terminal,
  CLI, web and desktop entrypoints. Keep it as the one launch point; do not
  collapse domain services into this file.
- Mainline `core/inference_jobs.py` currently has no reservation columns,
  reservation-operation journal, reservation binding methods, or injected
  reservation service. `core/inference_runtime.py` builds encrypted job
  storage without a reservation dependency. `api/launcher.py` creates the
  inference-job service before the reservation ledger and does not compose the
  two. Consequently the mainline API currently does not provide the complete
  reservation-bound inference lifecycle represented by the old reservation
  PR stack.
- Mainline `core/device_resource_reservations.py` already provides a fenced
  ledger and callback-based active-reservation transitions. The missing work
  is the durable cross-database saga in the job service and its API/worker/
  launcher composition, not another standalone reservation implementation.
- Preserve the existing encrypted payload contract in
  `core/inference_jobs.py`: `ChunkedInferencePayloadCipher` wraps
  `AESGCMCredentialCipher`, and associated data is bound to
  `[1, job_id, owner_id, field_name]`. A reservation port must not change
  ciphertext or AAD semantics.
- PR #1088 currently changes 12 files (3,929 additions / 161 deletions), has
  229 commits, and is based on
  `feat/inference-job-reservation-binding-20261121`, not main. Its latest
  patch contains a durable operation journal, reserve/bind/cancel/complete/
  renew/expiry recovery, revocation integration, and extensive race/crash
  tests. It is valuable source material, but the stacked history and schema/
  lifecycle dependencies make a wholesale merge unsafe. Port the saga in
  reviewable mainline slices and preserve lock order: pairing/jobs database
  before reservation ledger.
- PR #1606 remains a much larger draft (272 files, 42,068 additions, 971
  deletions; 1,064 commits) based on another non-main integration branch.
  It is not a safe integration unit.
- PR #1610 adds the classified cloud-consent store/routing foundation;
  PR #1611 adds 10-file provider/runtime dependency composition (202
  additions / 13 deletions, 15 commits). #1611 is based on the non-main
  #1610 integration branch, which itself is part of the wider integration
  stack. Do not port #1611's composition in isolation: first verify and port
  the request-bound grant, policy, digest and gateway contracts from #1610.
- PR #1519 still needs a full active-surface audit before its approved-skill
  wiring is ported. A change limited to the legacy agent is insufficient
  unless CLI, web, desktop, hosted specialists and task workers all enforce
  the same persistent review and one-shot invocation approval.

### GitHub and CI state

- Repository default branch is `main`; the repository connection has push
  permission. Main is currently reported as unprotected, with required status
  checks disabled. This is a production-governance gap: configure branch
  protection/rules and required CI before treating main as a release branch.
- The branch search returned its first 100 results and a continuation cursor;
  this is not a complete audit of every remote branch. Continue pagination
  before retiring or consolidating branches. No branch was deleted or merged.
- Exact push-triggered Actions for `e30848b198fc4d87a9efe493408642bff309eb24`: 16 of 17 workflows are
  completed successfully; `Yuki quality gates` remains pending. Native
  desktop packages have completed successfully. This is not a full CI pass.
- No local test execution, clean-install verification, security sign-off,
  or production deployment was performed as part of this refresh.

### Safe next implementation sequence

1. Port the reservation saga from #1088 against current main's schema and
   encryption contract, beginning with journal/schema and unit-level
   transaction tests; do not expose reservation-bound dispatch until binding,
   cancellation, completion, renewal, revocation and restart recovery are
   covered.
2. Wire one reservation-service instance through the strict encrypted
   inference factory and API launcher only after the service contract is
   complete; keep the local worker fail-closed when a reservation is absent
   or stale.
3. Integrate #1610/#1611 cloud authorization only after the grant store and
   gateway contract are present on main; no allowlist or prompt boolean is
   sufficient authorization.
4. Resolve branch protection and exact-head CI gates before release claims.

## Live refresh — 2026-12-22 10:05 UTC+04 (main `90a2019dc3cc1b6b67425784caabde182497077f`)

### Exact-head CI

- Refreshed push-triggered workflow runs for `90a2019dc3cc1b6b67425784caabde182497077f`.
- 15 focused workflows have completed successfully in this snapshot, including inference execution evidence, workflow safety, dependency audit, task runtime/retry, specialist coordination/worker, authentication security, approved workspace changes, and engineering workflow checks.
- `Yuki quality gates` remains **pending**; `Native desktop packages` remains **in progress**. Therefore exact-head CI is incomplete. No full CI pass, local test run, clean-install verification, or production sign-off is claimed.

### Reservation lifecycle: source contract and integration blockers

- Mainline `core/device_resource_reservations.py` exposes authenticated `reserve()`, fenced `renew()`/`release()`, `with_active_reservation()`, bounded `expire_stale_reservations()`, and device-revocation invalidation. The ledger is a separate SQLite database from the inference/pairing database in the current launcher.
- `with_active_reservation()` requires the caller to hold the pairing/jobs write fence first; it then acquires the reservation-ledger transaction. Preserve this global order: pairing/jobs DB → reservation ledger.
- `core/inference_jobs.py` still has no reservation-operation journal, reservation ID/fencing binding, or reserve/cancel/complete/renew/reconcile saga. It correctly retains encrypted payload fields and the AAD contract `[1, job_id, owner_id, field_name]`; that contract must remain unchanged.
- `core/inference_runtime.py` still builds the encrypted job service without a reservation-service dependency. `api/launcher.py` constructs the inference service before the reservation ledger and only injects the ledger into `DeviceAgentService`. `automation/local_inference_worker.py` renews only the job lease. A launcher-only wiring change would not make this safe.
- PR #1088 is still open and unmerged; its current description reports 12 changed files, 3,929 additions and 161 deletions. It contains a substantial durable operation journal and recovery design for reserve/bind, cancellation, completion, synchronized lease renewal, expiry and revocation. It is based on the historical reservation-binding stack, not main. Treat it as source material and port only after reconciling the exact current source and tests; do not merge the stacked history wholesale.
- PR #1606 remains an open, unmerged 272-file / 42,068-addition integration stack. Its description documents useful reservation, revocation, erasure, consent, heartbeat and storage work, but its size and non-main ancestry make it unsuitable for wholesale integration.
- PR #1519 remains open and unmerged (7 files; 132 additions / 2 deletions). It proposes routing the common agent invocation boundary through persistent skill review while retaining first-party invocation approval. Mainline `core/agent.py` still uses the legacy `PermissionGate` and `OneShotSkillApprovals` directly; it does not inject `ApprovedSkillRuntime`. The PR is stacked on #1512, so it cannot be transplanted blindly. Audit CLI, desktop, web, specialist and task-worker execution paths before adopting it.

### Branch inventory continuation

- The reservation branch search returned 15 candidate branches on its first page and no additional results on the continuation page. The inference branch search returned 30 results with a continuation cursor; the wider branch audit is not complete.
- Candidate reservation branches include `feat/inference-job-reservation-binding-20261121`, `feat/inference-reservation-lease-fencing-20261121`, `feat/reservation-pairing-lock-integration-20261121`, `fix/inference-cancel-releases-reservation-20261121`, and `fix/recoverable-resource-reservations`. Names alone do not establish mergeability or compatibility.
- No PR was merged or closed, no branch was deleted, and no new PR was created in this refresh.

### Next implementation gate

Port the reservation saga as a compatibility-preserving change to mainline: durable intent before each cross-database mutation; exact owner/device/job/task/reservation/fencing checks; idempotent reserve/bind/cancel/complete/renew; startup and worker-poll reconciliation; revocation fencing; and crash/race tests for every commit boundary. Keep inference dispatch disabled unless the job and reservation are both live and bound to the same exact generation. Only then wire the same ledger instance through the encrypted inference factory, launcher and worker heartbeat. Preserve `main.py` as the lightweight canonical dispatcher rather than turning it into a monolith.

## Follow-up recovery — 2026-12-22 (task approval binding)

- Selectively recovered the security change proposed by PR #1473 directly onto `main`; no PR merge was performed.
- `core/agent_orchestration.py` now binds each approval action to a SHA-256 fingerprint of the agent and exact task contract (task ID, description, required capabilities, dependencies and approval flag). The raw task description is not copied into the approval reason.
- `tests/test_agent_orchestration.py` adds a regression proving distinct task contracts receive distinct approval actions and that private task descriptions do not appear in approval reasons.
- `docs/AGENT_ORCHESTRATION.md` now reflects the task-scoped approval and the existing bounded/detached JSON result validator.
- Commits: `ca68eef059ce4d8f8a446f9ac125858e1bf4d242`, `e170232c04ce2ec6ee20294d0d8ad47f3e27d058`, `f5659a84fd1898ae717e24067f7d5a79c3e22f1d`.
- Exact-head CI for `f5659a84fd1898ae717e24067f7d5a79c3e22f1d` was still pending/queued when checked. No local test execution is claimed.

## Additional PR/branch reconciliation

- PR #1174's actor-scoped idempotency fix is already present in mainline `automation/agent_coordinator.py`; its branch is substantially behind main and its quality-gates run previously failed. No cherry-pick or merge is needed. The PR's own description correctly notes that actor-scoped idempotency alone does not provide complete tenant isolation.
- PR #1514 proposes chmod of an existing owned parent directory to 0700. Mainline `core/sqlite_file_security.py` has a stricter policy: it refuses a pre-existing parent with group/other permissions rather than changing permissions on a directory that may be shared by other application data. The PR's core security goal (protect SQLite WAL/SHM sidecars) is already enforced by requiring an owned private parent. Do not port the chmod behavior; add focused tests for the refusal policy if missing.
- PRs #1538–#1545 form a strict stack: #1538 → #1539 → #1540 → #1541 → #1542 → #1543 → #1544 → #1545. #1538's bounded result validator and orchestration code already exist on main, but #1539 onward depend on a non-main activation/deployment base. Do not merge #1545 or any later stack member directly into main.
- Reservation branch first page again lists 15 candidates; a continuation cursor remains. Candidate branch names do not prove compatibility. The durable reservation saga in PR #1088 remains the source to reconcile, not a wholesale merge target.
- No PR was merged or closed and no branch was deleted.
