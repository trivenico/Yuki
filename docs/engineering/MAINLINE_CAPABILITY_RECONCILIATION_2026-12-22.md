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
