# Yuki engineering continuation — 2026-12-27

This report records a verified repository review. It is not a production-readiness declaration.

## Canonical main and CI snapshot

- Canonical branch: `main`.
- Reviewed HEAD: `b5374fd68def13579439cae5c9a7158d7301705b`.
- Exact-HEAD push workflows: 17 observed; 16 queued and 1 pending at review time.
- Combined commit status returned no status entries.
- No completed exact-HEAD CI pass was available in this snapshot. Recheck before any release decision.

## Current application composition

- `main.py` is the canonical lightweight dispatcher for terminal, desktop, web/API and CLI. It lazily imports the selected surface. Keep it as the single entry point; do not move domain logic into this file.
- `core/conversation_application_runtime.py` owns shared conversation service/store composition and lifecycle.
- `core/conversation_service.py` provides owner-scoped persistent conversations, generation leases and optional consented memory-context injection.
- `core/local_cli_runtime.py` composes persistent local chat, owner identity, encrypted memory, and a deny-all local tool runtime.
- `core/local_brain_application_runtime.py` composes provider selection, local/hosted specialist workers and Brain planning. It currently remains a separate composition root from the conversation runtime.
- `core/brain_runtime.py` persists bounded plans and delegates task dispatch to the specialist coordinator.
- `learning/service.py` already provides owner-isolated consent, consent epochs, structured experience/preferences and advisory improvement proposals. These signals do not automatically retrain foundation-model weights.
- `core/production_release_gate.py` is a read-only checklist and currently reports blocked/not verified; it is not release attestation.

## Historical PR and branch review

### PR #1498 — shared Brain and persistent chat application runtime

This draft proposes one application composition root that reuses the Brain-owned provider for conversation generation, routes CLI/terminal chat through the shared runtime, exposes explicit memory-consent controls, and rolls back partial startup. This is a coherent integration candidate because current main has separate Brain and conversation composition roots. Do not merge the full stack based only on `mergeable=true`: its tests have not been executed in this environment, and its complete changed-file/dependency set still needs review against the current main head.

### PR #1484 — memory provenance and conflict integrity

Current main already has `core/memory_context.py` with source identity, provenance, bounded confidence/timestamps, correction lineage, duplicate handling and conflict metadata validation. `ConversationService` already supports optional owner-specific memory injection. The historical branch is highly divergent (the comparison returned 990 commits ahead and 2,821 behind, with a very broad diff), so do not merge it wholesale. Identify any exact missing behavior and port only a narrow, independently tested change.

### PR #1388 — consent-aware experience ledger

Main already has owner-scoped learning and structured task experience foundations. The PR's optional TaskRuntime hook is not proof that the lifecycle is wired in the production host. Verify the actual composition and consent-generation semantics before recovering any part; preserve privacy-minimizing structured signals and fail-closed consent.

### PR #800 — Yuki-Core training and local inference

The PR describes a small byte-tokenizer/decoder training prototype and bounded Safetensors local inference. Its own scope states it is not a capable general assistant or production model. It may be useful as an isolated research runtime, but it must not replace the current provider-backed assistant or be presented as AGI/ASI. Promotion requires licensed dataset provenance, signed artifacts, quality/safety evaluations, resource limits, performance benchmarks and deployment lifecycle evidence.

### Other inspected branches

Branch pages 3–4 contain memory provenance, retention, management API, memory intelligence, owner-scoped memory, model catalog/routing, native desktop, MCP/OAuth, and provider transport work. Branch presence is only a discovery signal. Several lineages are hundreds or thousands of commits divergent; compare dependency and test contracts before selective recovery.

## Priority engineering sequence

1. **Shared application composition:** reconcile Brain/provider and conversation lifecycles into one owner-scoped application runtime; preserve one provider lifecycle, explicit shutdown ordering, startup rollback, authenticated identity boundaries and deny-by-default tools.
2. **Inference admission:** complete the trusted queued-job reservation coordinator and crash/restart reconciliation before enabling reservation-backed admission. Keep API admission fail-closed until dual ownership/fencing and idempotency tests pass (issues #576 and #568).
3. **Worker isolation:** replace closure-captured worker targets with spawn-safe reconstruction and authenticated bounded IPC; prove OS resource limits, cancellation, lease fencing, crash recovery and no uncertain-task replay.
4. **Memory and learning:** finish owner-wide retention/export/erasure and consent-revocation races; keep memory text untrusted and learning structured, opt-in and auditable.
5. **Provider and tool governance:** complete request-bound cloud consent, OAuth revocation, tool approvals, action journaling and audit; preserve local-only/fail-closed defaults until verified.
6. **Release evidence:** exact-commit CI, Linux/Windows packaging smoke tests, fresh install/upgrade/rollback, backup restore, security review, SBOM/provenance and independent sandbox acceptance.

## AGI/ASI capability contract

Treat AGI/ASI as product capability targets measured through evaluations, not as a marketing label or achieved state. Build and measure reasoning, long-context retrieval, consented preference adaptation, planning, specialist collaboration, evidence-grounded decisions, creative task performance, tool-use reliability, calibration and recovery. Everyday improvement should use owner-approved memory, retrieval, explicit feedback and evaluated outcomes; it does not mean silently training model weights from private conversations. Recursive self-improvement remains proposal-only: approval must be explicit and bound to the exact proposal/scope, with separate authorization for tests and deployment. No automatic code application, commit, merge or deploy.

Use Python for orchestration. Add Rust, CUDA C++, Triton, JAX, C++, Mojo/MAX or TypeScript only when a measured bottleneck or product requirement justifies the extra build/runtime surface.

## Actions and limitations in this pass

- Reviewed the current main commit, exact-head CI/status, main entrypoint, conversation runtime, memory context and local CLI composition.
- Reviewed current open PR and issue search results (100 PR results and 34 open issues returned) and additional branch pages. Search results are bounded; this is not a claim that every PR/branch in the repository has been exhaustively audited.
- No PR was created, merged, closed, retargeted or modified.
- No branch was deleted, rewritten or force-updated.
- No source code was changed in this pass. Tests could not be executed through the available GitHub repository connector; no test pass is claimed.
- This documentation update is a traceable engineering checkpoint, not a production-readiness claim.


## Follow-up verification — consent-epoch replay boundary

A deeper read of `api/learning.py`, `learning/service.py`, `learning/consent.py` and `tests/test_learning_api.py` corrected an earlier integration-gap hypothesis: current main already exposes authenticated, owner-scoped explicit feedback at `POST /v1/learning/feedback`, pairwise preferences at `POST /v1/learning/preferences`, consent controls, insights and proposal APIs. Do not duplicate this surface or import PR #1595 wholesale.

A narrower security/reliability gap remains in the feedback path:

- `OwnerLearningService.consent_state_for_owner()` exposes a monotonically changing `consent_epoch`.
- `record_task_outcome()` can require `expected_consent_epoch` and rejects stale events after consent revocation/re-enable.
- `record_user_feedback()` currently checks only the current local-learning flag while holding the owner lifecycle lock; it does not accept/verify an expected consent epoch.
- `GET /v1/learning/consent` currently returns the two consent booleans, not the epoch, and `POST /v1/learning/feedback` does not accept an epoch.
- Existing tests cover feedback opt-in, owner isolation, idempotent event replay and revocation erasure, but the inspected feedback tests do not cover replay of a pre-revocation event after consent is re-enabled.

**Safe next patch:** expose the current epoch in the authenticated consent response (additive field); require the feedback client to send the epoch it observed when the feedback event was created; add `expected_consent_epoch` to `record_user_feedback()` and compare it under the same per-owner lifecycle lock before writing. Decide compatibility explicitly (prefer rejecting feedback without an epoch after a versioned transition rather than silently accepting stale clients). Add tests for stale epoch rejection after revoke/re-enable, current epoch acceptance, same-epoch idempotent replay, cross-owner isolation, and concurrent revocation. Keep event IDs content-free and never add conversation text to the ledger.

This is a code-review finding only. No source implementation or test execution is claimed in this follow-up.


## Implementation update — feedback consent-epoch enforcement

On 2026-12-27, the consent-epoch replay hardening was implemented directly on canonical `main` in three commits:

- `436e7d2` — `learning/service.py`: require a non-negative integer `expected_consent_epoch` for explicit feedback; compare it to the current consent generation while holding the existing per-owner lifecycle lock; refuse writes when consent is disabled or the generation differs.
- `f87483b` — `api/learning.py`: include the epoch in authenticated consent GET/PUT responses, require it in feedback payloads, validate its exact integer type, and return HTTP 409 `stale_learning_consent_epoch` for stale submissions (403 remains the no-consent response).
- `341eebe` — `tests/test_learning_api.py`: update feedback requests to carry the observed epoch and add a revoke/re-enable stale-event regression test, while retaining idempotent replay coverage.
- `dc3b4d2` — `tests/test_learning_api.py`: explicitly assert that a valid feedback payload without an observed epoch is rejected without writing a signal.

The API intentionally rejects feedback payloads that omit the epoch; clients must fetch the authenticated consent state and attach that generation to the feedback event. Task outcomes and preferences retain their existing contracts. No transcript, prompt or response content is added to the learning ledger.

### Validation status

The exact final source/test commit `dc3b4d2289937b12b8ae6834c6e8680f04d74129` has 17 push workflow runs visible, all queued at the time checked; combined commit status returned no status entries. The GitHub repository connector cannot execute the Python test suite locally. Therefore this implementation is committed but **not yet test-verified**; do not describe it as passing CI until completed results are inspected.


## Shared local application runtime — implementation checkpoint (27 Dec 2026)

A new mainline composition module and focused regression suite have been added directly to `main`:

- `029a4be` — `core/yuki_application_runtime.py`: compose the existing `LocalBrainApplicationRuntime`, stable local owner identity, encrypted/consent-gated `OwnerMemoryService`, and persistent `ConversationApplicationRuntime` under one application owner.
- `0ae3f0b` — `tests/test_yuki_application_runtime.py`: add coverage for shared Brain/conversation composition, provider-manager lookup on each model call, conversation-before-provider shutdown order, startup rollback and invalid step limits.
- `b8f6212` — align lifecycle test fixtures with the current `LocalWorkerRuntime` contract.
- `2c09a8d` — preserve the original startup exception if Brain cleanup also fails.

The conversation model adapter resolves `provider_manager.current_provider()` on every turn, so an approved provider selection change is reflected on the next chat turn instead of retaining a stale provider instance. Chat's tool registry remains deny-all; durable specialist task execution remains governed by its existing approval and worker boundaries. Conversation storage closes before the Brain-owned provider/worker lifecycle.

This is a new composition foundation, **not yet wired into the default terminal/desktop/API launchers or `main.py` dispatch**. That integration is deliberately staged until the new module's tests and lifecycle behavior are verified; do not claim the full application now runs through this module.

### Validation status

Exact latest source commit `2c09a8d7179d81d09dae63fb24eba566bfc81dcc` currently has 17 push workflow runs queued/pending and no combined status entries. Tests were not executed locally through the available GitHub connector. This code is committed but not yet test-verified. Do not call the runtime production-ready or merge dependent PRs until exact-head CI and supported-platform tests complete.

### Historical branch correction

The divergent `architecture/shared-yuki-application-runtime` branch is a design reference only (1,058 commits ahead / 2,083 behind at the last comparison). Its draft implementation imports `OwnerMemoryContextFactory`, which does not exist on current `main`, and passes an unsupported `trusted_builtin_instances` keyword to `ApprovedSkillRuntime`. The mainline implementation above instead uses the existing `OwnerMemoryService.context_for_owner` contract and omits optional skill composition until it is reconciled against the current constructor. Do not merge that branch or copy its optional-skill path as-is.


### Canonical launcher integration

- `e1e83b6` adds `run_local_chat()` to the shared application runtime. It creates a persistent owner-scoped conversation, sends turns through the dynamically resolved provider, and closes the shared runtime on exit.
- `19d7069` adds the lazy `python main.py chat` dispatch while preserving the existing standby/terminal, desktop, web and CLI routes.
- `34d890c` adds launcher tests for lazy chat dispatch and argument rejection.
- `df32fd0` normalizes the configured workspace to one absolute path before composing Brain, owner identity and memory, preventing relative-path configuration from splitting their durable state roots.

This makes the new shared runtime reachable from the canonical `main.py` entrypoint as the explicit `chat` surface. The legacy standby terminal, desktop launcher and authenticated API still retain their existing composition roots; migrating those surfaces to the same runtime remains a separate integration task and is not claimed complete.


## Request-bound cloud authorization composition — mainline reconciliation (27 Dec 2026)

Selective recovery from the still-draft PR #1611 has been committed directly to `main`; neither #1610 nor #1611 was merged:

- `f80dc3c` — expose optional trusted `cloud_authorization_gateway`, authenticated `cloud_principal`, and explicit `cloud_policy_revision` injection on `build_yuki_application_runtime()`, forwarding the values only to the Brain/provider composition root.
- `69ac8a9` — test top-level forwarding of the exact injected dependencies.
- `1117c72` — update injected Brain factory fixtures for the explicit dependency parameters.
- `9a07c80` — reject partial dependency sets, malformed gateway interfaces, untrusted Principal shapes and invalid policy revisions before Brain/provider startup. These values are not read from YAML/config or user prompts.
- `39d6422` — test partial-context rejection, malformed principal rejection and the fact that config-supplied authorization-shaped values are ignored.

The current provider factory, HybridProvider classified dispatch, durable single-use consent store and audited AuthorizationGateway already exist on `main`. This recovery adds only the missing top-level composition seam. It does **not** create an authenticated host session, issue a cloud consent grant, or enable cloud inference by default. The normal local chat launcher supplies no cloud authorization context, so cloud generation remains fail-closed. A future authenticated host integration must resolve the current session principal and issue/consume a one-shot grant bound to the exact invocation, task, public classification, prompt digest and provider destination; it must also test retries, streaming, provider switching, logout/account switching and audit failure.

PR #1611 remains draft/open and PR #1610 remains draft/open. Both are stacked/divergent; neither was merged. PR #1611's useful forwarding behavior was selectively reconciled, but its broader test/host integration gaps remain. No branch was deleted or rewritten.

Validation on exact latest source commit `39d64229cc44967f2b0dc5921854130e368b0884`: 16 push workflows observed (queued/pending), no combined status entries. Tests were not run locally. No CI pass or production-readiness claim is made.


### Compatibility follow-up

- `f911601` and `33b9b82` preserve the existing injectable Brain factory contract: trusted cloud arguments are forwarded only when the complete explicit dependency set is supplied. With no cloud authorization, no new keyword arguments are passed to existing custom factories.
- Latest exact source/test commit is `33b9b82b6233129acdccf3e2a7409eb82d1bc565`. Its 16 push workflows are pending/queued and combined status is empty. No local test execution is available in this connector session.


## Explicit memory-consent controls in canonical chat (27 Dec 2026)

Selective recovery from the draft shared-runtime PR #1498 adds owner-scoped memory controls to the existing `python main.py chat` surface:

- `4381531` — `handle_local_memory_command()` handles `/memory context status|enable|disable` using the application runtime's stable local owner identity and existing `OwnerMemoryService` consent API.
- Enabling memory requires a second direct confirmation. Disabling revokes future context retrieval immediately while retaining saved notes. Neither command writes conversation text into memory.
- `b930c10` — two regression tests cover owner scoping, confirmation/cancellation, disable retention messaging and rejection of unknown subcommands. The shared application runtime test module now contains ten test methods.

This makes the existing consent service manageable from the canonical persistent chat without introducing a second memory store or changing default consent (still disabled unless explicitly enabled). It is not a full terminal migration: the legacy integrated terminal still uses its separate provider/Brain composition and rich skill command surface. The safe next integration must preserve those commands and reuse one provider lifecycle; replacing the legacy terminal with the reduced chat loop would be a regression.

Validation: latest source/test commit `b930c10653b27f239554963b72f29f46e97d22db` has not been run locally. CI must be checked on the exact documentation commit after this record is committed. No test pass is claimed.


## Legacy terminal consolidation review — 27 Dec 2026

The next shared-runtime integration was reviewed against the current `main` source rather than replacing the terminal with the reduced persistent-chat loop.

### Verified current ownership split

- `main.py` already lazily dispatches the default/explicit terminal, `chat`, CLI, desktop and web surfaces. Keep it as the canonical lightweight dispatcher; do not move composition logic into it.
- `integrated_terminal.py::_build_terminal_brain_components` currently calls `create_provider(config)`, constructs `YukiAgent` and `ApprovedTaskAgent`, creates a second `build_local_worker_runtime(...)`, then constructs a separate `Planner` and `BrainRuntime`.
- The terminal closes `ai.provider` directly in its `finally` block. Its rich command surface also uses the local worker runtime for Brain plan/status and the supervision dashboard.
- `core/yuki_application_runtime.py` already composes the Brain-owned provider manager, local workers, persistent conversation store and owner memory. It exposes `provider`, `brain`, `workers`, `conversations`, `owner_id` and an application-level `close()` lifecycle.
- `core/local_brain_application_runtime.py` constructs the provider runtime, hosted/local specialist workers and Brain once. Rebuilding any of these from the terminal would duplicate provider/worker ownership.

### Safe migration contract

The terminal migration must preserve every existing explicit command and keep the separate approval boundaries. The intended seam is an injected `YukiApplicationRuntime` (or a narrowly typed runtime protocol) consumed by the terminal composition helper:

1. Build the shared application runtime once from the same validated config and normalized workspace.
2. Construct the terminal's `YukiAgent` and `ApprovedTaskAgent` against the shared runtime's currently selected provider; do not call `create_provider` or `build_local_worker_runtime` again.
3. Reuse the shared Brain and worker runtime for `/brain plan`, `/brain status` and dashboard supervision. Keep the legacy standalone `Planner` only where the existing `/plan` command requires its separate proposal/memory behavior.
4. On startup failure and normal exit, close the application runtime exactly once; never close the borrowed provider directly. Ensure all terminal-owned auxiliary resources (memory, audit, voice, network/security helpers) have deterministic cleanup where their APIs require it.
5. Add focused tests for one provider/worker construction, provider-switch behavior between tasks, startup rollback, terminal command compatibility, dashboard wiring and close ordering. Keep chat tools deny-all and existing per-action approvals intact.
6. Only after these tests and exact-head CI pass should the default terminal be switched. Do not remove the explicit `chat` surface or make `main.py` a domain-logic container.

### Historical terminal branches checked

The following refs were compared against current `main`; all are substantially divergent and are discovery sources, not safe merge candidates:

- `runtime/terminal-provider-shutdown`: 49 commits ahead / 2,106 behind; includes an older integrated terminal, dispatcher rewrite and provider-manager changes.
- `brain/terminal-memory-consent-gating`: 82 ahead / 2,106 behind; includes terminal memory-consent work and broad conversation/runtime changes.
- `fix/terminal-planner-in-unified-runtime`: 336 ahead / 2,106 behind; includes the shared runtime lineage plus many unrelated specialist, knowledge and API changes.
- `fix/integrated-terminal-plan-command`: 232 ahead / 2,106 behind; includes a large unrelated Knowledge Core and runtime stack.
- PR #1498 remains draft/open and targets `cli/brain-command-surface`, not `main`. Its reported mergeability is not evidence that its very broad stack is compatible or validated. Memory-consent controls have already been selectively recovered on `main`; the remaining terminal integration should be implemented against the current mainline contracts, not by merging its branch.

### Validation snapshot

- Latest reviewed commit before this documentation follow-up: `988b7d439ee43096b13103b978e7bc417fcf378e`.
- Its 17 push workflows were queued (16) or pending (1); combined status had no entries.
- The repository connector cannot run the Python test suite locally. No test pass, exact-head CI pass, or production-readiness claim is made.
- No PR was created, merged, closed, retargeted or modified. No branch was deleted, rewritten or force-updated.


## Follow-up PR, branch and CI triage — 27 Dec 2026

### Latest CI observation for the current mainline documentation commit

For `02b186c75ba740634a118910f0e4dbd9c67e173a`, GitHub returned 17 push workflow runs: 9 queued and 8 pending at the time of this observation; all had null conclusions. The combined commit status endpoint returned no status entries. These are not passing checks. Re-query before any release decision.

### Additional historical PR review

- PR #1498's description confirms the terminal integration is part of a much broader stack: canonical CLI/terminal consolidation, capability inventory, skill discovery/audit, specialist catalog and intent routing, provider readiness/health, operator-supervised task controls and request-scoped tool authorization. A number of these foundations are already present on current main. The PR remains draft/open and targets `cli/brain-command-surface`; its reported mergeability does not validate its base or stack.
- PR #1545 proposes POSIX worker-fleet readiness and lifecycle work, but explicitly does not provide OS sandboxing, resource limits, filesystem confinement or secret isolation. Treat it as a later optional host-specific adapter, not a substitute for spawn-safe cross-platform worker isolation.
- PR #1595 documents owner-consented preference learning and separate model-training eligibility. Its own safety notes correctly state that it does not retrain model weights and that learning-ledger deletion is not account-wide erasure. Reconcile implementation against current main before recovering anything; do not imply daily conversations update foundation-model weights.

### Additional branch inventory

A further 100 branch names were inspected after the previously recorded 600-entry inventory (700 names observed across those searches; GitHub pagination remains incomplete). This page surfaced additional families for:
- terminal composition, memory consent and provider lifecycle;
- shared resource lifecycle and local Brain composition;
- authenticated terminal entrypoints and atomic task/worker transitions;
- Knowledge Core schema/repository design and source-scoped authorization;
- extensive security audits covering API tenancy, memory provenance, worker isolation, provider routing, tool execution, secrets, and supply-chain controls;
- AGI/agentic intelligence roadmap and capability documentation.

Branch names alone do not establish code quality, test status, or integration. No branch was merged, deleted, rewritten, or force-updated during this review.

### Updated execution order

1. Terminal runtime ownership seam: borrow the shared provider manager and workers; preserve legacy commands, skill approvals, dashboard and Brain plan/status.
2. Verify existing CI and remove duplicate/conflicting workflows only through a separately reviewed, evidence-backed maintenance change; do not assume the queued workflows are healthy.
3. Complete the inference admission coordinator (issues #576 and #568) without weakening exact worker-claim fencing.
4. Finish worker isolation and effective resource limits (issues #562 and #567); POSIX fork-based fleet work alone is not cross-platform production isolation.
5. Finish owner-wide erasure, persistence concurrency and backup/recovery semantics (issues #339/#338, #345, #1072).
6. Complete Linux/Windows packaging and security acceptance (issues #367, #327, #331).
7. Only then evaluate GPU/accelerator backends. Add CUDA C++, Triton, JAX, Rust, C++, Mojo/MAX or TypeScript where measured workloads justify them; keep Python as orchestration and avoid speculative multi-language complexity.

No source-code change was made in this follow-up because the repository connector cannot run the focused terminal test suite. The current source seam is well understood, but a safe implementation requires tests for dynamic provider resolution, terminal-owned resource cleanup, dashboard/Brain continuity, startup rollback and legacy command compatibility before switching the default terminal.


## Terminal resource-shutdown fix — 27 Dec 2026

### Mainline source change

- `integrated_terminal.py` now closes its terminal-owned `LocalWorkerRuntime` before closing the provider borrowed by its specialist handlers.
- Worker cleanup failure is reported with a sanitized diagnostic and does not prevent provider cleanup.
- Broken terminal output during cleanup does not mask shutdown.
- Existing command behavior and the legacy composition path are unchanged; this is a lifecycle correction, not yet the shared-application-runtime migration.

### Regression coverage added

`tests/test_integrated_terminal.py` now additionally verifies:
- worker shutdown occurs before provider shutdown;
- provider cleanup still occurs if worker shutdown raises;
- cleanup remains safe if the terminal output callback itself is broken.

These tests were committed but could not be executed through the GitHub connector. Exact-head CI is required before treating the fix as validated.

### Remaining terminal integration

This change closes a concrete resource leak in the current terminal but does not yet consolidate its provider and worker construction into `YukiApplicationRuntime`. The migration remains blocked on preserving legacy command semantics while reusing manager-backed dynamic provider adapters, persistent conversation behavior, existing skill registration/approval, and the shared worker/Brain instance. Do not claim terminal consolidation complete.


## Legacy PR #1592 reconciliation — 27 Dec 2026

A file-by-file check confirms that the principal skill-improvement governance implementation proposed by draft PR #1592 is already present on canonical `main`. The checked modules and tests include:

- `core/skill_improvement_proposals.py`: versioned, owner-scoped, metadata-only proposal ledger with append-only audit events and independent review.
- `core/authorized_skill_proposals.py`: session-derived owner/author identities, authenticated reads, reviewer permissions and author/reviewer separation.
- `core/skill_proposal_evidence.py` and `core/skill_artifact_store.py`: bounded read-only evidence verification and immutable artifact staging.
- `core/skill_proposal_promotion_gate.py`: digest-bound preflight; it does not install, activate or execute proposed code.
- `api/skill_proposals.py` and `api/runtime.py`: authenticated API composition.
- Regression suites: `tests/test_skill_improvement_proposals.py`, `tests/test_authorized_skill_proposals.py`, `tests/test_skill_proposal_promotion_gate.py`, and `tests/test_skill_proposals_api.py`.

This is selective implementation already on main, not a reason to merge the entire draft PR. The HTTP rollback route deliberately remains fail-closed until exact trusted-registry revocation is composed. The current proposal workflow is advisory and human-reviewed; it does not grant Yuki autonomous permission to modify or activate skills. These tests were inspected but not executed in this audit.


## Legacy specialist and desktop PR reconciliation — 27 Dec 2026

### PR #1580 — desktop tasks on the shared specialist runtime

The draft introduces a desktop-specific worker composition over an existing `TaskRuntime`, a bounded explicit cycle, owner-derived authorization and provider-health tracking. Current main has `automation/local_worker_runtime.py`, which already composes the durable `TaskRuntime`, `WorkerSupervisor`, specialist catalog/handlers, activation registry, provider-health store, learning reconciliation and recurring-automation state. The draft's new `automation/desktop_worker_runtime.py` is not present on main. Do not add it as a second worker supervisor without reconciling the existing runtime and desktop authenticated controller. The missing behavior to verify is whether desktop action boundaries invoke the existing shared runtime, not whether another supervisor can be constructed.

### PR #1581 — bounded specialist results and explicit allowlists

The proposed `core/agent_results.py` and `core/agent_orchestration.py` are present on main (both fetched from the canonical branch). The allowlist and bounded-result behavior must be reconciled against current main before any further change; do not duplicate the modules or import the PR workflow/config changes blindly.

### PR #1583 — approved specialist activation in hosted Brain

The current main `automation/local_worker_runtime.py` already accepts an activation registry and builds the specialist coordinator/worker composition. Current `core/approved_skill_runtime.py` also enforces exact constructor-time trusted built-in identity, persistent review for imported skills, and one-shot invocation approval. PR #1583 adds hosted-specific provider-health and activation wiring; this remains a candidate for a focused authenticated-host composition review, not wholesale merge.

### PR #1585 — approval-bound sandbox foundation

The PR is a broad draft containing workflow, launcher, authorization and sandbox changes. Its presence and mergeability are not evidence that a production sandbox exists. Preserve the current fail-closed approval boundary; require a concrete host isolation contract, OS resource limits, filesystem/secret confinement, process lifecycle tests and cross-platform evidence before adopting execution changes.

### Exact-main CI snapshot

For `7088895cb8029d818cd35d6c4963366db0b6bff7`, GitHub returned 17 push-triggered runs: 15 queued and 2 pending, all with null conclusions. The combined commit-status endpoint returned no entries. This is not a completed CI pass. The repository connector cannot execute local Python tests. No source change was made in this review because the candidate desktop/hosted-runtime changes require end-to-end command, authorization and lifecycle regression tests before they can be safely integrated.


## Legacy capability and release-scope reconciliation — 27 Dec 2026

### Additional legacy PR reconciliation

A fresh open-PR inventory returned 100 entries (GitHub search is capped and is not an exhaustive inventory). The following current-main files were fetched and compared with representative draft diffs:

- **PR #1492 — 100 specialist profiles:** `automation/specialist_catalog.py` is already on main and defines the 100 bounded profiles. They are routing profiles, not 100 independently running model instances. The draft's catalog CLI/docs and local worker changes need path-by-path reconciliation; do not merge the branch wholesale.
- **PR #1578 — provider health and desktop specialists:** `automation/local_worker_runtime.py` already composes provider health with the durable local specialist runtime. The hosted control plane also has `automation/hosted_specialist_runtime.py` and `ProviderHealthStore`. Verify the remaining desktop UI call path and lifecycle integration before adopting more wiring.
- **PR #1555 — hosted specialist control plane:** the current hosted runtime is present, but its documented contract deliberately starts no workers and denies task execution until an owner-scoped execution service and isolated worker host are configured. Do not treat metadata/activation governance as production hosted execution.
- **PR #1593 — intelligence assessment:** `intelligence/status.py` and `intelligence/benchmark_catalog.py` are present on main. The benchmark catalog explicitly treats learning, memory, reasoning, decision quality, performance and creativity as measured capabilities, not self-certified AGI/ASI. The draft workflow matrix includes macOS, which conflicts with issue #367's explicit Windows/Linux-only product scope; it also changes the Python test matrix. Do not adopt that workflow without a deliberate supported-platform and Python-version decision.
- **PR #1595 — consent-gated preference learning:** `learning/service.py` already composes owner-isolated consent, experience, preference and advisory improvement-proposal stores. Stored preferences and task signals are not foundation-model weight training; training eligibility remains a separate consent and evidence decision.
- **PR #1598 — account erasure:** `core/account_erasure_ledger.py` is present, but its module contract is metadata-only. It explicitly does not delete all stores, revoke remote credentials or purge backups. Account-wide erasure is therefore not complete.
- **PR #1597 — conversation deletion:** `api/conversations.py` and `core/conversation_store.py` already contain owner-scoped deletion and generation/erasure fencing. Reconcile tests and edge cases rather than importing a duplicate endpoint.
- **PRs #1603 and #1604 — Knowledge Core quality fixes:** their diffs propose stricter request validation and bounded nested metadata validation. These are candidates for exact-function comparison and focused regression tests; no blind cherry-pick was made.
- **PR #1606 — erasure-fence integration:** current memory and conversation components expose owner-erasure fencing, but end-to-end coverage across every store and backup remains an open acceptance requirement.

### Supported desktop platform documentation

Issue #367 explicitly scopes desktop packaging to Windows and Linux, with macOS out of scope. The README and installation guide previously described the Unix installer as supporting macOS as well. Updated both documents to state Windows/Linux-only support and to avoid implying macOS packaging or release acceptance. This is a documentation correction, not evidence that the packaging issue is complete.

### Branch inventory

A fresh unfiltered branch query returned the first 100 branch names and a continuation cursor. It includes older architecture, terminal/runtime, memory-consent, CI, security-audit, intelligence-roadmap and Knowledge Core branches. The result is one page only; it is not a complete branch audit. Branch names are discovery leads, not evidence of compatibility. No branch was merged, deleted, or rewritten.

### Current implementation boundary

The 100 specialist profiles, benchmark dimensions, owner-consented learning service, hosted specialist governance and account-erasure ledger are useful foundations already on main. Important execution and production gates remain: desktop/terminal shared runtime composition, authenticated hosted worker execution with real isolation, complete erasure and backup revocation, queued inference admission, Windows/Linux packaging acceptance, persistence concurrency/recovery, and exact-head CI. Do not enable automatic self-modification, model-weight training, or production release based on module presence alone.


### Additional branch comparison — specialist and intelligence capability families

Seven representative branches were compared directly against current `main`:

| Branch | Ahead / behind | Decision |
|---|---:|---|
| `docs/evidence-backed-specialist-capabilities` | 3 / 2,986 | Only three commits, but very stale; review the capability-manifest delta and tests as a targeted candidate. |
| `docs/local-first-intelligence-evolution-contract` | 1 / 2,862 | Documentation-only candidate; do not merge the stale branch wholesale. |
| `docs/production-acceptance-integration-matrix` | 1,130 / 2,116 | Highly divergent, mostly historical workflow additions; no wholesale integration. |
| `feat/agent-capability-orchestrator` | 3 / 2,862 | New orchestrator implementation is stale relative to current agent orchestration; compare semantics before reuse. |
| `feat/agent-runtime-security` | 28 / 2,116 | Contains agent-task-store and security changes, but overlaps current `core/agent_orchestration.py` and `core/agent_results.py`; selective review only. |
| `feat/agentskills-markdown-import` | 19 / 3,000 | Skill-pack, licensing and evaluation changes require provenance/license and current-registry reconciliation. |
| `feat/agent-workforce-registry` | 951 / 2,828 | Large divergent workforce and sandbox stack; no wholesale merge. |

These comparisons report commit divergence and changed-file summaries, not test correctness. No branch was merged, deleted or rewritten. Continue reviewing branch families in bounded batches, prioritizing deltas that fill a verified current-main acceptance gap and have matching regression coverage.


### Additional legacy branch audit — runtime, inference, memory and OAuth

A further ten high-signal branches were compared to canonical `main` in parallel. All were divergent; commit counts are not a quality or merge-safety signal:

| Branch | Ahead / behind | Reconciliation |
|---|---:|---|
| `feat/inference-job-reservation-binding-20261121` | 60 / 2,224 | Revisit only the reservation saga/tests against the newer encrypted operation journal; stale API/runtime and device service additions are not mergeable as a unit. |
| `feat/inference-reservation-lease-fencing-20261121` | 46 / 2,224 | Same reservation foundations with different job-service delta; retain current main's live-claim fencing until owner-admission is separately designed. |
| `feat/inference-lease-renewal-main-20261121` | 8 / 2,224 | Candidate lease-renewal regression cases; validate against current fencing generation and no-replay behavior. |
| `feat/desktop-shared-conversation-adapter` | 219 / 2,863 | Broad component-registry architecture is substantially divergent; do not replace current application runtime composition. |
| `feat/companion-conversation-session` | 14 / 2,996 | Candidate persona/conversation behavior, but current persistent conversation service is the canonical storage and generation boundary. |
| `feat/hybrid-memory-retrieval` | 10 / 2,988 | Collective vault and hybrid retrieval are separate capability candidates; no import without owner isolation, consent, provenance, deletion and retrieval-evaluation review. |
| `feat/evolution-execution-gate` | 3 / 2,988 | Small candidate gate/test set; compare with current skill proposal promotion gate and human approval digest contract before reuse. |
| `feat/oauth-revocation-disconnect` | 4 / 2,898 | Adds local owner-scoped disconnect behavior and tests; not an account-wide erasure coordinator. |
| `feat/owner-controlled-memory-management` | 194 / 2,937 | Very broad stale branch with duplicate memory, embedding, device and worker implementations; no wholesale merge. |
| `feat/native-desktop-foundation-mainline` | 75 / 2,855 | Contains companion, consent and desktop tests, but diverges from current runtime and package layout; use as a targeted behavioral reference only. |

### OAuth disconnect and erasure safety finding

Open PR #1600 adds owner-scoped local credential/connection deletion and an interactive OAuth disconnect service. Its current test contract permits local credential deletion after a failed remote revocation attempt. That can be a user-initiated disconnect policy, but it must not be reused as the account-erasure policy without a distinct durable attempt journal: ambiguous provider outcomes during erasure must remain pending and must not be blindly retried or reported as remotely revoked.

Open PR #1608 proposes composing a host-owned OAuth erasure service into the conversation runtime and binding it to the same conversation erasure fence. The current main `api/runtime.py` does not yet accept that service, and `core/account_erasure_ledger.py` remains metadata-only. This is a real integration gap, but the PR is draft and requires its complete service, adapter, crash-recovery and exact-head test contracts before adoption. No partial import was made.

### Provider-health accounting candidate

Open PR #1570 adds a failed health outcome for an unavailable live provider probe. This is a small, plausible reliability-accounting fix, but the PR's shown test delta also changes an unrelated invalid-NUL-input expectation. Validate the exact current handler and test semantics before adopting only the probe-accounting behavior. No code change was made without a runnable regression suite.

### Production readiness reminder

Current `.github/workflows/tests.yml` defines Linux Python 3.10/3.11/3.12 and Windows Python 3.11 full-suite coverage, installed CLI checks, Linux Qt smoke and Linux/Windows isolated-provider tests. These are configured gates, not evidence of a pass. Continue requiring exact-commit completed workflow conclusions before calling a change validated.


### Additional branch comparison — evolution, planning, companion and release

Ten more branches were compared to current `main`:

| Branch | Ahead / behind | Decision |
|---|---:|---|
| `feat/unified-frontier-intelligence` | 96 / 2,989 | Adds independent evidence collection and verification concepts; assess against current specialist audit and skill proposal evidence before reuse. |
| `feat/versioned-benchmark-registry` | 369 / 2,999 | Very large agent-runtime and infrastructure divergence; current benchmark catalog exists, so no wholesale merge. |
| `feat/streaming-conversation-runtime` | 30 / 2,989 | Current conversation service/runtime already exists; inspect only missing streaming cancellation and recovery cases. |
| `feat/shared-companion-application-runtime` | 6 / 2,867 | Small candidate for a companion composition seam; must not create a second owner-memory or conversation-store owner. |
| `feat/planner-dag-validation-mainline` | 2 / 3,007 | The current main planner already has bounded DAG validation; branch is not a missing-feature import. |
| `feat/portable-release-build-orchestrator` | 232 / 2,864 | Large stale installer/release pipeline; compare against current Windows/Linux acceptance gates before selective adoption. |
| `feat/safe-self-evolution-worktrees` | 17 / 2,989 | Provides an isolated Git worktree/checkpoint utility with tests and no generated-code execution, merge, push or deploy. Strong candidate for a future supervised local developer tool, but it has not been integrated or tested on current main. |
| `feat/sandbox-execution-runtime-composition` | 995 / 2,864 | Large divergent sandbox/runtime stack; no wholesale merge without a host-isolation and authorization audit. |
| `feat/specialist-worker-fleet-lifecycle` | 380 / 2,184 | Broad worker fleet/API/workflow implementation; current local and hosted foundations differ materially. |
| `feat/product-capability-readiness-contracts` | 3 / 2,872 | Current `core/capability_manifest.py` has stricter runtime type checks; do not replace it with the older branch version. |

### Supervised self-evolution candidate review

The isolated-worktree branch is aligned with the required human-supervised improvement policy: it records a checkpoint, creates a separate worktree, refuses dirty source checkouts, validates session-bound branch/tag identifiers during cleanup, preserves committed branch work, and does not execute agent-generated code or push/merge/deploy. Its six tests cover key path and destructive-action boundaries. However, the branch is nearly 3,000 commits behind and has not been executed against current main or on supported Windows/Linux hosts. It is a candidate, not a production-ready feature. Any future integration must retain explicit owner approval for test execution, review, promotion and deployment as separate actions.

### Current-main planner and capability contracts

The bounded DAG planner and evidence-backed capability manifest already exist on main. The branch comparisons surfaced stricter validation opportunities, but the current main versions include protections absent from the older branch (including strict field types and tuple checks). Keep the current implementations as canonical and add only narrowly justified tests or fixes after executable validation.


### Focused existing-PR verification — readiness redirects and provider health

Fresh open-PR discovery again returned the 100-result cap, so it is not exhaustive. Targeted checks were performed in parallel for #1570, #1599, #1611, #1510, #1526 and #1608. No PR was merged, closed, retargeted or modified.

- **PR #1526 (Ollama readiness redirect prevention):** its core implementation is already present on current main: `core/readiness.py` uses a `HTTPRedirectHandler` that rejects redirects and a custom opener. Current `tests/test_readiness.py` includes a local HTTP-server regression proving the redirect target is not requested. Already recovered; do not duplicate.
- **PR #1570 (provider health failure accounting):** current `automation/specialist_worker.py` already records a failed provider outcome when the live probe fails, with bounded probe latency and fail-closed telemetry persistence. Current tests include the failed-live-probe gate. The PR is not a clean incremental source change against current main; no cherry-pick needed.
- **PR #1611 (trusted cloud consent):** broad changes touch Brain, provider factory/hybrid routing, erasure artifact registry and specialist worker tests. Existing shared runtime has trusted cloud gateway/principal/policy injection and validation; do not merge the broad draft without a path-by-path diff and exact-head CI.
- **PR #1510 (approved/quarantined external skills):** current main already has `core/approved_skill_runtime.py`; reconcile catalog/pack additions only against persistent review, exact built-in identity and owner approval gates. No wholesale import.
- **PR #1599 (owner memory erasure/security bootstrap):** broad and currently non-mergeable; spans API, memory, storage, workers, audit, Postgres and many tests. Treat as an integration proposal, not a ready fix. Account-wide erasure remains unverified.
- **PR #1608 (host-owned OAuth erasure):** currently non-mergeable; candidate composition must preserve durable remote-revocation attempt state and ambiguous-outcome recovery. No import.

Two apparent fixes are already present on main, while the remaining drafts cross trust, erasure and runtime boundaries. Bulk merging would add risk rather than accelerate a reliable release.


### Resource-discovery reconciliation — cgroup v1/v2 and fractional CPU

Freshly re-read the current `main` implementation and regression fixtures for open issues #567, #570 and #573, and compared all three matching legacy cgroup branches against main.

- `core/device_agent_client.py` now resolves cgroup v1 and v2 process membership through bounded `/proc/self/mountinfo` parsing, controller/mount-root matching and path containment checks. Its compatibility fallback is used only when mount metadata is unavailable.
- `tests/test_effective_container_resources.py` currently contains an actual newline-terminated v1 mountinfo fixture for `/tenant/container123`; the previously reported literal-backslash-n fixture defect is no longer present in the fetched current file. It also contains nested mount, malformed quota, fractional millicore and traversal cases.
- Fractional scheduler capacity is already represented in millicores in `core/distributed_model_scheduler.py`; the planner remains read-only and refuses legacy-only/unknown effective capacity.
- `core/cgroup_evidence.py` is a separate read-only evidence observer. It explicitly does not attest enforcement; do not treat its observations as proof of an OS sandbox.
- The three legacy branches `fix/cgroup-mountinfo-resolution`, `fix/cgroup-mountinfo-resolution-v2`, and `fix/cgroup-mountinfo-resolution-v3` are all highly divergent (30/2940, 16/2940, and 19/2940 ahead/behind respectively) and include duplicated device-agent/pairing/scheduler modules. No wholesale merge is justified.

Disposition: the core cgroup mount-resolution and fractional-capacity source paths are present on main, but issues #567/#570/#573 should remain open until exact-current-head CI and supported-host evidence pass. Do not close based on source presence alone. The independent reservation/dispatch gaps remain #568/#576.


### Supervised evolution and terminal composition branch audit — 27 December

A fresh parallel comparison covered the self-evolution and terminal/runtime branch families.

**Evolution branches**
- `phase125-safe-self-evolution-core` is 256 commits ahead / 3,192 behind and changes 100+ paths across provider factories, config, approval, execution journals, sandboxing, recovery, release gates, workflows and tests. `phase126-self-evolution-inventory-ci-fix` is 255 / 3,192; `phase111-durable-evolution-operations` is 215 / 3,192. These are historical platform snapshots, not safe merge candidates.
- `feat/evolution-execution-gate` is only 3 commits ahead but adds a preparation-only gate and tests. The gate returns an immutable sandbox spec after a callback returns literal `True`; it does not launch a sandbox or execute generated code. The callback is not wired to Yuki's persistent owner/session approval store, so the module alone does not establish authenticated one-shot approval.
- `feat/evolution-review-verification-contracts` is 3 commits ahead and provides useful commit-bound review/CI data shapes. However, reviewer identity and evidence IDs are caller-supplied fields; this module does not authenticate reviewers or fetch/verify GitHub CI evidence. Its decision only permits a merge proposal, not a merge.
- Main already has `core/self_improvement.py`, which validates reviewable proposals and explicitly does not apply patches, execute generated code, commit or deploy. A safe future integration should compose the current proposal digest with the persistent owner approval/audit system and exact-head CI evidence. Test execution and deployment must remain separate approval scopes.

**Terminal/runtime branches**
- `fix/terminal-planner-in-unified-runtime` is 336 / 2,121 and changes the terminal, provider, skill, API, conversation, worker, CLI and desktop composition paths. It is not a narrow terminal adapter and must not be merged wholesale.
- `feat/shared-companion-application-runtime` is 6 / 2,870 and adds a separate companion runtime/capability-manifest surface; current main already has persistent conversation and owner-memory services. Reconcile only behavior not already covered, avoiding a second memory or conversation owner.
- `architecture/shared-yuki-application-runtime` is 1,058 / 2,121 and is a broad divergent platform tree. No wholesale merge.
- Current `integrated_terminal.py::_build_terminal_brain_components` still calls `create_provider()` and `build_local_worker_runtime()` separately. The terminal's rich command/dashboard surface must be preserved while migrating it to the existing `YukiApplicationRuntime`; simply routing terminal to `run_local_chat()` would drop those commands and dashboard semantics.
- Current `main.py` remains a lazy dispatcher and should stay that way.

**Disposition:** no branch or PR was merged or modified. The small evolution branches are useful design references, but need integration against the current authenticated approval and CI evidence services plus regression tests before source recovery. The next source milestone remains a terminal adapter that borrows the shared Brain/provider/worker lifecycle and preserves terminal commands, with one deterministic shutdown owner.


### Terminal integration dependency map — fresh mainline inspection

Re-read the current terminal, shared application runtime, local Brain runtime, agent, worker runtime and terminal tests on the current mainline.

**Verified ownership and call graph**
- `build_yuki_application_runtime()` owns `LocalBrainApplicationRuntime`, persistent `ConversationApplicationRuntime`, owner memory and the bounded deny-all chat agent loop.
- `LocalBrainApplicationRuntime` owns `ProviderApplicationRuntime` and `LocalWorkerRuntime`; its lifecycle closes workers before the provider. The outer Yuki runtime closes the conversation store before releasing the Brain runtime.
- `YukiApplicationRuntime.provider` is a borrowed current-provider accessor, not a second provider owner. Its `workers` and `brain` properties expose the already-composed objects.
- `integrated_terminal.py` still creates a provider directly with `create_provider(config)`, then creates a second worker runtime with `build_local_worker_runtime(workspace, ai.provider)`, and a separate `Planner`/`BrainRuntime`. The dashboard receives that separately-created worker runtime.
- The terminal's rich commands also instantiate memory/indexing, recovery audit and self-healing, reminders, daily evolution, voice/STT/wakeword, network/security lab, Docker sandbox, firewall, IDS and speaker verification helpers. Those are terminal-owned resources and are not automatically closed by the shared Yuki runtime.
- Existing terminal shutdown closes its local workers before its provider. A migration that calls `YukiApplicationRuntime.close()` must remove the old borrowed-provider/worker close path to avoid double-close, and must add deterministic cleanup for terminal-owned helpers.

**Safe migration sequence (not yet implemented)**
1. Build exactly one `YukiApplicationRuntime` in the terminal composition root using the already-loaded config and normalized workspace.
2. Construct `YukiAgent` and `ApprovedTaskAgent` with the runtime's borrowed current provider; do not call `create_provider()` or `build_local_worker_runtime()` again.
3. Reuse `runtime.workers` for dashboard and worker commands, and reuse `runtime.brain` for Brain commands. Preserve the terminal's legacy `Planner` only if a command requires proposal-specific behavior not exposed by the shared Brain; document that distinction and do not construct a second worker owner.
4. Keep the shared runtime in a single outer ownership scope. On all normal exits and startup failures, close terminal-owned auxiliary resources first, then call the shared runtime close exactly once. Never close its borrowed provider directly.
5. Add regression tests for one provider factory call, one worker factory call, dynamic provider switch on subsequent turns/tasks, all existing command routes, dashboard actor/session wiring, startup rollback after each auxiliary constructor, terminal helper cleanup, and close order (terminal helpers -> conversation store -> worker runtime -> provider).
6. Keep `main.py` lazy and unchanged as the dispatcher. Default terminal behavior changes only after the complete test suite and exact-commit Windows/Linux CI pass.

**Validation:** GitHub source inspection only; no Python tests were executed in this session. The latest workflow runs observed for the preceding commit were still queued/pending with no completed conclusion. This is an integration plan, not a claim that terminal migration or production readiness is complete.


### Follow-up terminal branch and CI audit — 27 December 2026

A new read-only pass checked the latest main commit, terminal/runtime branch families, the canonical launcher, the terminal composition root and its lifecycle tests.

**Current main and CI**
- Current main HEAD at inspection: `00dc593c947f13df73a55c05bd4e0520fccdc7b9` (`docs: map terminal integration ownership boundaries`).
- `main.py` remains a small lazy dispatcher for chat, terminal, desktop, web/API and CLI. Keep implementation in modular runtime packages.
- The 17 GitHub Actions runs associated with this push were queued or pending; the combined commit status contained no completed status entries. No CI pass is established by this observation.

**Additional terminal/runtime branch comparisons**
- `runtime/terminal-provider-shutdown`: 49 commits ahead / 2,123 behind; its diff spans API, Brain, conversation runtime, terminal, main launcher, provider manager, CLI and tests. It is not a focused patch against today's main.
- `fix/initialize-terminal-planner`: 258 / 2,123, with a broad historical platform diff across runtime, Knowledge Core, API, provider, CLI, terminal and tests.
- `fix/integrated-terminal-plan-command`: 232 / 2,123, likewise a broad historical integration stack, not a safe single-purpose merge.
- `brain/terminal-memory-consent-gating`: 82 / 2,123 and touches API, memory, conversation, terminal, provider and CLI composition.
- `feat/wire-local-worker-runtime-dashboard`: 6 / 3,020; it adds a second worker runtime/dashboard/task-control implementation. Current main already has a composed local worker runtime and dashboard path, so reconcile behavior rather than add a parallel supervisor.
- Branch search results are paginated (the two searches returned cursors); this is a targeted audit, not a claim that every repository branch has been enumerated.

**Source-level finding**
- The current terminal builder still calls `create_provider(config)` and `build_local_worker_runtime(workspace, ai.provider)`, while `build_yuki_application_runtime()` already owns the shared Brain, provider manager, worker runtime, persistent conversation store and owner memory.
- The terminal has a substantial auxiliary-resource surface (memory/indexer, recovery audit, reminders, evolution, voice, network/security and sandbox helpers). A safe migration must own and close those resources explicitly; simply swapping the provider/worker constructor risks double-closing shared resources or leaking terminal helpers.
- Existing tests cover terminal worker-before-provider cleanup and provider startup rollback, but do not yet establish shared-runtime reuse, one-construction guarantees, terminal auxiliary cleanup, dashboard session wiring or full command compatibility.

**Disposition**
- No PR or branch was modified, merged, closed, retargeted or deleted. No new PR was created.
- No source patch was pushed: the terminal migration crosses several lifecycle owners, and this connector cannot execute the Python test suite. Pushing an unexecuted ownership refactor would be unsafe.
- Next implementation gate: introduce a testable terminal composition adapter that accepts an already-built shared runtime and explicit auxiliary-resource lifecycle, then add focused tests for exactly-once ownership, startup rollback, command compatibility, dashboard actor/session binding and shutdown order. Only then consider switching the default terminal path, after exact-HEAD CI passes on supported Linux and Windows.
- AGI/ASI remain capability targets to evaluate through concrete benchmarked performance (reasoning, memory retrieval, planning, decision quality, creativity, adaptation and safety), not claims of achieved superintelligence. Everyday task/conversation learning should remain consent-controlled retrieval and preference/experience updates; it does not imply automatic foundation-model weight training.

### Targeted legacy capability PR recheck — 27 December 2026

Re-fetched five open draft PRs to distinguish already-recovered capabilities from genuinely missing integration. The repository's open-PR search returns at most 100 results and is not exhaustive.

- **#1498 — shared Brain/persistent chat runtime:** still open and draft, marked mergeable by GitHub, but its proposal spans 301 files, 38,769 additions, 789 deletions and 953 commits. The key shared-runtime behavior is already present on main in `core/yuki_application_runtime.py`, `core/local_brain_application_runtime.py`, `core/conversation_application_runtime.py`, `main.py` and their tests. The remaining terminal migration is a focused integration gap; the PR's mergeable flag does not make this 38k-line historical stack safe to merge. No merge.
- **#1580 — desktop approved-task worker:** still open/draft and not mergeable; 17 files, 623 additions, 37 deletions and 45 commits. Its proposed desktop worker creates a dedicated `WorkerSupervisor`, task handlers, health store, manifest store and activation registry over a desktop `TaskRuntime`. Before recovery, verify whether current desktop controller and task store already provide equivalent ownership; avoid a second supervisor or duplicate governance database. No merge.
- **#1592 — trusted built-in skill approval dispatch:** still open/draft and not mergeable; 27 files and 85 commits. Main already contains `core/approved_skill_runtime.py` and the exact-instance / persistent-review trust boundary. The PR adds CLI wiring and dispatch changes; reconcile the exact current `yuki.py` builder and tests before considering a narrow patch. No merge.
- **#1593 — evidence-based intelligence assessment / ASI catalog:** still open/draft and not mergeable; 13 files and 35 commits. Main already contains `intelligence/status.py` and `intelligence/benchmark_catalog.py` from the earlier selective recovery. The PR's proposed workflow matrix includes macOS, while current supported packaging acceptance remains Linux and Windows. Do not import its workflow wholesale or represent catalog dimensions as achieved AGI/ASI.
- **#1595 — consent-gated preference learning:** still open/draft and not mergeable; 41 files and 186 commits. Main already has the owner-isolated consent, preference and experience-learning service. Verify CLI/API/worker composition and erasure semantics path by path; local preference learning must not be conflated with automatic model-weight training or account-wide erasure. No merge.

**Priority decision:** the next code milestone remains the terminal shared-runtime adapter, not another application runtime. In parallel, existing mainline blockers remain pre-claim reservation admission (#576/#568), owner-wide erasure and persistence/recovery, and OS-enforced worker isolation/resource limits. The current production admission guard remains fail-closed. No PR was created, merged, closed, retargeted or edited in this audit.

### Latest mainline blocker and branch-family pass — 27 December 2026

**Verified repository head:** `005fa419c7e98b29d90f2834347106dbcce0bc7c`. The latest push lookup returned 17 Actions runs, all queued or pending, and no completed combined status entries. This is not a test pass.

**Branch inventory sampled in parallel (search results are paginated):**
- Terminal: `brain/terminal-memory-consent-gating`, `feat/authenticated-terminal-entrypoints`, `fix/atomic-terminal-task-audit`, `fix/atomic-worker-lease-terminal-transition`, `fix/authenticate-terminal-tool-dispatch`, `fix/initialize-terminal-planner`, `fix/integrated-terminal-plan-command`, `fix/terminal-planner-in-unified-runtime`, `runtime/terminal-provider-shutdown`, and related branches.
- Inference: `feat/inference-job-reservation-binding-20261121`, `feat/inference-lease-renewal-after-no-replay-20261121`, `feat/inference-reservation-lease-fencing-20261121`, `feat/inference-worker-central-authorization`, `fix/inference-cancel-releases-reservation-20261121`, `fix/inference-claim-fencing`, `fix/inference-expired-lease-no-replay`, and related branches.
- Erasure: `fix/host-owned-oauth-erasure-composition-dec19`, `integration/conversation-erasure-knowledge-dec19`, `privacy/account-erasure-contract-clean`, `privacy/oauth-local-erasure-adapters-clean`, `privacy/owner-memory-erasure-clean`.
- The returned branch-search cursors show these are samples, not a complete branch inventory. No branch was changed.

**Current blocker acceptance facts:**
- Issue #576 explicitly keeps `POST /v1/inference/jobs` fail-closed with `503 reservation_bound_admission_unavailable`. Main has exact worker-claim/reservation fencing, cancellation release intent and revocation reconciliation, but lacks the trusted queued-job admission coordinator and cross-database crash recovery. Do not relax the guard or reuse worker-claim authorization for pre-claim reserve/bind.
- Issue #568 confirms scheduler planning remains read-only; no atomic capacity reservation should be inferred from idle heartbeat or planned placement.
- Issue #339 remains open for serialized local persistence and failure semantics. Existing erasure fencing and store-level deletion are not a substitute for transaction/concurrency/recovery acceptance.
- Issue #367 remains open; supported desktop release targets are Linux and Windows only. Packaging, frozen-runtime smoke tests and release gates remain outstanding; macOS is explicitly out of scope.

**Additional old-PR review:**
- #1611 (cloud-consent authorization) is marked mergeable but remains draft. Main already has the trusted gateway/principal/policy-revision injection foundation; the branch is not a reason to merge without current provider-selection and consent-boundary tests.
- #1545 (POSIX worker fleet) is marked mergeable but remains draft. Its own patch uses `fork` and requires a single-threaded bootstrap; it does not establish cross-platform spawn reconstruction, OS memory limits, filesystem/secret confinement or a complete sandbox. Do not treat it as production isolation.
- #1608 (host-owned OAuth erasure composition) is not mergeable and imports `core/oauth_erasure_service.py`, which is not present on main. Its shared-fence identity checks are useful design evidence, but the dependency and end-to-end remote revocation/recovery must be implemented and tested before integration.

**Terminal integration detail:** current `integrated_terminal.py` creates its own provider, `YukiAgent`, `ApprovedTaskAgent`, local worker runtime and Brain runtime. Current `core/yuki_application_runtime.py` already composes the shared provider manager, Brain, owner memory and persistent conversation runtime. The terminal also creates separate memory, indexer, recovery audit, reminders, evolution, voice, security, sandbox and firewall helpers. A correct adapter needs an explicit ownership graph for all these resources and must preserve the command loop. It is not safe to replace the terminal with `run_local_chat()`, which has a different and intentionally smaller command surface.

**Decision for this pass:** no source-code change was pushed. The available GitHub connector can inspect and commit files but cannot run the Python suite or a supported-host package matrix. A new terminal ownership adapter without executable regression validation would be an unverified lifecycle refactor. The next code change must be made with runnable tests for one provider/worker construction, borrowed-resource non-closure, startup rollback, auxiliary cleanup, dashboard session binding, existing command compatibility and shutdown ordering. CI must then run on the exact commit before default-terminal cutover.


## Mainline continuation — 29 December 2026

### Trusted local owner identity across Brain and chat

A focused integration gap identified during review of the historical shared-runtime PR #1498 was corrected directly on canonical `main`:

- `core/yuki_application_runtime.py` now resolves the stable local owner identity before Brain composition and passes it as the trusted `owner_actor_id`.
- `core/local_brain_application_runtime.py` exposes that host-owned identity parameter and forwards it to `build_local_worker_runtime`.
- `tests/test_yuki_application_runtime.py` and `tests/test_local_brain_application_runtime.py` assert that the application and worker factory receive the same owner identity.
- This fixes the owner-identity mismatch only. It does **not** complete conversational Brain handoff, one-time approval, durable handoff intent, crash/replay recovery, or cross-owner/session-expiry acceptance. Chat tool execution remains deny-all; do not enable direct Brain dispatch from conversation.

Main commits, in order:
- `0ae7d30c82ceb9131229e45f8892f28ae222a24f` — add trusted owner identity to local Brain composition.
- `6b45c538f41978b9a6a49593f1fab79caf78fb34` — test worker owner identity propagation.
- `d6aabd46b96e2422203ba3a647fe4d1bdd679fea` — pass the persistent local owner identity into Brain composition.
- `7630d525b915bfc46389dcf15884e128b3634eb4` — test shared owner identity between Brain and conversation runtime.

The exact-head push workflows were created for `7630d525b915bfc46389dcf15884e128b3634eb4`; at the time of this checkpoint, all queried jobs were queued or pending. No passing CI result is claimed and no local test suite was run through the GitHub connector.

### Historical PR reconciliation

- PR #1498 remains draft/open/unmerged. Its base is a historical non-main branch, and its 301-file branch is deeply divergent from current main. The shared application runtime and several of its capabilities have already been selectively integrated. Continue narrow recovery only; do not merge the branch wholesale.
- PR #1189 is a task-mutation delegation-revocation fence stacked on #1188. It requires parent-chain review and exact-head concurrency tests before merge.
- PR #1423 changes CI concurrency in 19 workflow files; its current mergeability is false and CI is pending. Do not merge on the basis of commit count alone.
- PR #1593's read-only intelligence status and unscored benchmark catalog are already represented on main; no duplicate ASI catalog is needed.

### AGI/ASI evidence boundary

AGI/ASI remain capability horizons, not verified current properties. The engineering roadmap requires separate reproducible evidence for reasoning, learning, memory retrieval, performance, decision quality, problem solving, creativity, human benefit, robustness and oversight. Everyday conversation may improve consented memory and preference adaptation; it does not silently train or rewrite foundation-model weights. Benchmark results never grant permissions or expand autonomy.

### Release boundary

Yuki remains a restricted developer preview. Mainline CI, Windows/Linux acceptance, trusted process isolation, inference reservation admission/recovery, secure desktop distribution, Windows private-data permissions, provider acceptance, and end-to-end consent/erasure workflows remain release gates. No PR was created, merged or closed in this checkpoint.
