# Yuki autonomous evolution architecture

## Product direction

Yuki should improve through use in four connected but separately governed loops:

1. **Experience learning** — learn task preferences and outcomes from normal use when local-learning consent is enabled.
2. **Skill evolution** — identify repeatable successful workflows, draft reusable data-only skill packs, validate them, and ask for approval before registration or invocation.
3. **Model evolution** — curate explicitly consented and licensed examples, fine-tune a separate local candidate, evaluate it, and require explicit promotion.
4. **Software evolution** — detect defects and capability gaps, propose bounded source changes, test them in an isolated branch/environment, and require approval before merge or deployment.

The loops share evidence and evaluation infrastructure, but one loop never inherits the permissions of another. A learned preference cannot authorize a tool. A skill cannot grant itself new permissions. A fine-tuned model cannot approve its own deployment.

## Existing Yuki foundations

- `learning.experience_store.ExperienceStore`: opt-in, minimal task outcome signals; no transcript capture.
- `learning.consent.OwnerLearningService`: owner-isolated persistent consent and ledger facade.
- `learning.insight_engine`: deterministic recommendations from content-free aggregate outcomes.
- `knowledge.training_dataset`: consent/provenance/license/redaction/review assertions and deterministic leakage-aware splits.
- `automation.evolution_manager`: immutable candidate lifecycle gate requiring passing tests, passing evaluation, human approval, a staged reference and a rollback reference before activation.
- `core.approved_skill_runtime`: separates skill discovery/registration approval from invocation approval.
- `automation.self_upgrade_pipeline`: digest-bound, explicit-path proposal builder; no patch application or execution.

## Lifecycle

```text
observe -> consented signal -> aggregate -> detect recurring gap
       -> propose improvement -> isolated validation -> evaluation
       -> human approval -> stage candidate + rollback
       -> explicit activation -> monitor -> rollback if regression
```

The lifecycle gate is an in-memory state machine, not yet a durable job scheduler. It does not itself launch workers, run tests, train models, install skills, apply patches, merge pull requests or deploy services.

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

The experience ledger, deterministic insights and lifecycle gate are foundations, not a completed autonomous self-improvement product. The optional TaskRuntime outcome hook is not enabled by default; its host must resolve the authenticated actor to the correct owner-scoped learning service and re-check consent. The lifecycle gate has no durable candidate store or authorized runner. A complete product still needs a durable, cancellable improvement-job queue; repeat-pattern detection; skill proposal generation and isolated skill tests; resource-aware local fine-tuning jobs; candidate artifact storage; and dashboard review. End-to-end tests and deployment runbooks are required before enabling unattended background jobs.
