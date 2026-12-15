# Yuki's autonomous evolution architecture

## Product direction

Yuki should improve through use in four connected but separately governed loops:

1. **Experience learning** — learn task preferences and outcomes from normal use when local-learning consent is enabled.
2. **Skill evolution** — identify repeatable successful workflows, draft reusable data-only skill packs, validate them, and ask for approval before registration or invocation.
3. **Model evolution** — curate explicitly consented and licensed examples, fine-tune a separate local candidate, evaluate it, and require explicit promotion.
4. **Software evolution** — detect defects and capability gaps, propose bounded source changes, test them in an isolated branch/environment, and require approval before merge or deployment.

The loops share evidence and evaluation infrastructure, but one loop never inherits the permissions of another. A learned preference cannot authorize a tool. A skill cannot grant itself new permissions. A fine-tuned model cannot approve its own deployment.

## Existing Yuki foundations

- `learning.experience_store.ExperienceStore`: opt-in, minimal task outcome signals; no transcript capture.
- `core.skill_packs`: data-only skill packs; imported Agent Skills markdown starts high-risk and requires Yuki-side review.
- `core.approved_skill_runtime`: separates skill discovery/registration approval from invocation approval.
- `automation.self_upgrade_pipeline`: digest-bound, explicit-path proposal builder; no patch application or execution.
- `core.self_improvement`: bounded source proposal validation and protected-path approval classification.
- `knowledge.training_dataset`: consent/provenance/license/redaction/review checks and deterministic leakage-aware splits.
- `providers.model_registry` and `evaluation.model_eval`: candidate evidence and human-reviewed model selection.
- `automation.evolution_manager`: lifecycle gate requiring passing tests, passing evaluation, human approval, a staged reference and a rollback reference before activation.

## Lifecycle

```text
observe -> learn signal -> detect repeated gap -> propose improvement
       -> isolated validation -> evaluation -> human approval
       -> stage candidate + rollback -> explicit activation
       -> monitor -> rollback if regression
```

The lifecycle gate is implemented as a state machine, not yet a durable job scheduler. It does not itself launch workers, run tests, train models, install skills, apply patches, merge pull requests or deploy services.

## What may be autonomous

- Record minimal signals after explicit local-learning opt-in.
- Aggregate outcomes and identify recurring task failure patterns.
- Draft skill, model and code improvement proposals.
- Generate tests and evaluation plans.
- Run already-approved, bounded validation jobs in a disposable worker with no production credentials.
- Compare candidate metrics and recommend the next improvement.
- Prepare a reviewable branch or release candidate through separately authorized services.

## What must remain gated

- Capturing raw conversation content for training: explicit, scoped consent.
- Importing a third-party skill or executable plugin: provenance, license, security review and explicit approval.
- Changing permissions, identity, policy, credentials, sandbox rules, CI, dependencies or deployment: human review.
- Activating a new skill, model or code release: explicit approval and rollback plan.
- Merging, publishing, deploying or changing production infrastructure: separate owner authorization.

## Local PC and OCI

Both environments should run the same versioned evolution contracts. The PC can use local Ollama and local training runtimes. OCI can run durable job orchestration, backups and optional GPU workers. Keep each environment's credentials, data and model caches isolated; do not sync raw training data or model artifacts to OCI unless the owner explicitly chooses that destination.

## Current implementation boundary

The experience ledger and lifecycle gate are foundations, not a completed autonomous self-improvement product. The next engineering steps are to connect task completion and user corrections to the signal store; add a durable, cancellable improvement-job queue; implement repeat-pattern detection; add skill proposal generation and isolated skill tests; add resource-aware local fine-tuning jobs; then connect all candidate types to the lifecycle gate and dashboard. End-to-end tests and deployment runbooks are required before enabling unattended background jobs.
