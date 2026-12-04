# Continuous learning: runtime signals and model training

Yuki's learning loop is designed to improve from use without silently changing its model or collecting private conversations by default.

## Two independent learning permissions

- **Local adaptation consent** allows Yuki to store small structured outcome signals (task category, outcome, strategy identifier and optional rating) for local analysis and retrieval/strategy improvements.
- **Model-training consent** is a separate permission. A signal is marked training-eligible only when both permissions are explicitly true.

The initial `learning.experience_store.ExperienceStore` is a local, cross-process-safe ledger. It stores no prompts, assistant responses, file contents or conversation transcripts. It supports aggregate summaries and deletion. The store uses Yuki's private-directory and atomic-write helpers; it is not encrypted independently, so the containing user data directory and backups must be protected.

Example:

```python
from learning.experience_store import ExperienceStore

store = ExperienceStore("~/.yuki/learning/experiences.json")
store.record(
    task_type="coding",
    outcome="success",
    strategy_id="plan_then_test",
    allow_local_learning=True,       # user opted into local adaptation
    allow_model_training=False,      # separate opt-in remains off
    user_rating=5,
)
print(store.summary())
```

Consent flags must come from an explicit user-controlled setting or action. Do not infer consent from normal usage, silence, a successful task, or provider configuration. If local-learning consent is off, the store writes nothing.

## What happens during normal use

1. Yuki completes a task using the currently active model and guarded tools.
2. If local adaptation is enabled, Yuki may record a bounded structured outcome signal. It must not automatically copy the conversation into this ledger.
3. Yuki can later use aggregate outcomes to identify weak task categories and propose strategy/evaluation improvements. Such proposals are not automatically trusted instructions.
4. If model-training consent is also enabled, eligible signals may be considered for a separately reviewed dataset. The ledger alone is not a fine-tuning dataset and does not contain enough prompt/response material to train model weights.
5. Dataset creation must independently apply provenance, license, privacy, redaction, human-review and leakage-split gates.
6. Fine-tuning runs in a background worker with resource limits and can be paused or cancelled. It must not block conversations or modify the active model in place.
7. Candidate weights are isolated, evaluated against held-out tests, reviewed by the owner and promoted only through an explicit action. Rollback to the previous model must remain available.

## Safety and operations

- No raw transcript collection by default. If a future feature needs examples, show the exact content and obtain explicit per-example or clearly scoped consent.
- Provide visible status, pause/resume, export and delete controls for learning data and jobs.
- Never train on secrets, credentials, sensitive personal data, unlicensed material or unreviewed content.
- Do not use live user conversations as evaluation holdout data without separate authorization.
- Keep inference and training resource budgets separate; use idle CPU/GPU capacity only within configured limits.
- Local PC and OCI workers use the same job format, but each environment keeps its own data, credentials, model cache and resource policy.
- Model-generated lessons and strategies are untrusted suggestions. They cannot grant permissions, alter security policy or add tools.
- A candidate model must never replace the active model just because its training job completed.

## Current implementation status

The experience ledger exposes content-free outcome aggregates by task category. `learning.improvement_proposals.ImprovementProposalStore` persists deduplicated workflow-improvement recommendations with an aggregate evidence digest. Proposals contain no task content and can be dismissed by an identified operator. Dismissing or retaining a proposal is not approval to generate, install, activate or deploy code, skills or models. `learning.insight_engine.analyze_experience_summary` applies minimum-sample and failure-rate thresholds to identify recurring weak categories and returns deterministic recommendations; partial outcomes are excluded from the failure denominator. These are advisory insights only and cannot create or activate skills, code or models.

The experience ledger is now optionally connected to `TaskRuntime` through explicit dependency injection. Hosts must supply both an `ExperienceStore` and a `learning_consent(actor_id)` callback returning exactly `(allow_local_learning: bool, allow_model_training: bool)`. Successful and failed task transitions record only the bounded category/outcome/strategy signal; task definitions, results, prompts, transcripts and artifacts are never copied. Missing, malformed or failing consent checks fail closed. Ledger write failures do not reverse an already committed task transition. The integration is opt-in and is not yet wired to a user-facing settings screen or enabled by default.

This is not continuous model training. The ledger does not schedule background training, create fine-tuning datasets or launch LoRA/QLoRA jobs. Existing dataset validation and model-evaluation modules remain separate foundations. A production host must still expose owner-controlled consent, review/export/delete controls, and a supervised worker before describing Yuki as continuously self-training.


## Specialist proposal review

`learning.proposal_review.ProposalReviewEngine` creates a deterministic review packet for each pending improvement proposal. Packets freeze a digest of the proposal evidence and require four separate role-scoped opinions: security, architecture, testing and evaluation. Reviews use bounded verdicts and allow-listed findings rather than free-form notes. Submissions require a trusted host authorization callback to verify the reviewer identity, role and packet. A blocking opinion stops further submissions; concerns remain visible even when all reviewers have responded. This module records review work only: it does not invoke model agents, grant tools or permissions, approve an evolution candidate, generate an artifact, or activate a change. A completed review packet is evidence for a later human decision, not authorization.


## Specialist-agent task orchestration

`learning.proposal_orchestrator.ProposalAgentOrchestrator` bridges pending proposal review packets to the existing durable `SpecialistAgentCoordinator`. It creates four isolated tasks with exact role capabilities (`proposal_review_security`, `proposal_review_architecture`, `proposal_review_testing`, `proposal_review_evaluation`). Each task requires normal workflow approval and requests no additional permissions. The adapter queues a plan only; it does not advance or execute it. The host must separately approve and dispatch through the existing task lifecycle. The coordinator remains responsible for actor authorization, capability routing, idempotency and dependency-safe dispatch. Missing role capability fails the plan rather than silently assigning a generalist.

The task brief contains only static rubric criteria and bounded aggregate proposal fields. It does not include prompts, transcripts, raw task results or file contents. The agent's task output is untrusted and must not be written directly into a review record: the host must parse it into allow-listed verdict/finding codes and submit it using an authenticated reviewer identity. The review engine's authorization callback must bind that identity to the assigned specialist and role. This adapter does not run live model agents itself and does not approve or activate improvements.


## Approved specialist review execution

`learning.proposal_review_worker.ProposalReviewWorker` dispatches the review plan through the existing coordinator and invokes `SpecialistTaskWorker` only for exact workflow names belonging to that plan. The workflow store supports an optional exact-name claim filter; unrelated queued work is not claimable by this review worker. Normal task approval and worker leases remain enforced by the existing runtime. The worker processes only completed results from the four expected review roles. It accepts a single strict JSON object containing exactly `verdict` and `findings`, rejects duplicate keys, extra fields, prose, unknown codes and inconsistent verdicts, then submits the opinion using a host-provided reviewer identity callback. The review engine independently authorizes that identity against the role and packet. Failed, unapproved or malformed outputs do not become review findings. This is an execution adapter, not a general autonomous code-change agent.


### Provider-backed review roles

The proposal review adapter now exposes `build_proposal_review_handlers`, which maps the four review identities to dedicated JSON-only model roles through Yuki's existing provider-manager routing. These roles use the existing selected provider by default; cloud routing remains disabled unless the host explicitly opts in, and provider preference routing does not silently fall back. `proposal_review_specialists()` supplies four `emit`-only specialist definitions with one exact review capability apiece and no additional permissions. Hosts still supply the coordinator authorization policy, worker service identity, review identity resolver and review-engine authorization callback. The ordinary testing/research/coding/reporting specialist prompts are not repurposed for review JSON, avoiding a behavioral change to existing general-purpose agents.


### Owner-controlled pause gate

`learning.control_plane.LearningControlPlane` provides a durable pause/resume switch for background learning execution. Missing or malformed state defaults to paused; read failures also fail closed. Only the host's trusted authorization callback may grant `learning:pause`, `learning:resume` and `learning:read`. Proposal review execution requires this control plane and checks it before plan dispatch and again before each worker claim. Pausing prevents new review tasks from being claimed; an already-running provider request may finish, but its result is not automatically treated as approval to change Yuki. The control state is local JSON protected by the repository's atomic-write and file-lock helpers; it is not a distributed cross-region kill switch.


## Supervised learning-cycle runner

`learning.proposal_generation_worker.LearningCycleRunner` provides a bounded, deterministic `run_once` entry point for a host scheduler. It requires the existing experience ledger, proposal store and durable learning control plane. The runner checks the fail-closed pause switch before reading the aggregate ledger, then creates or reuses evidence-deduplicated advisory proposals. Repeated runs are idempotent. It does not start a scheduler, invoke a model, dispatch specialist tasks, generate executable artifacts, train weights or activate changes. A deployment must schedule it explicitly, monitor it, and keep the learning control file on protected persistent storage. Missing or unreadable pause state results in a paused cycle.
