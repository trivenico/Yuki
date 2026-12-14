# Continuous learning: runtime signals and model training

Yuki's learning loop must improve from use without silently changing its model or collecting private conversations by default.

## Two independent permissions

- **Local adaptation consent** permits storage of small structured task outcome signals for aggregate strategy analysis.
- **Model-training consent** is separate. A signal is marked eligible only when both permissions are explicitly true.

The initial `learning.experience_store.ExperienceStore` ledger stores task category, outcome, strategy identifier, optional rating, consent eligibility and timestamp. It stores no prompts, responses, transcripts or file contents. The ledger is not a fine-tuning dataset and does not modify model weights.

Consent must come from an explicit user-controlled setting or action. Never infer consent from normal usage, silence, successful task completion or provider configuration. When local-learning consent is off, no record is written.

## Intended lifecycle

1. Yuki completes a task using the active, approved model and guarded tools.
2. If local adaptation is enabled, Yuki may record a bounded structured outcome signal.
3. Aggregate outcomes can inform proposed strategy or evaluation improvements; proposals remain untrusted.
4. If model-training consent is also enabled, eligible signals may be considered for a separately reviewed dataset.
5. Dataset creation must independently enforce provenance, license, privacy, redaction, human review and leakage-resistant splits.
6. Training runs in a background worker with resource limits, pause and cancellation.
7. Candidate weights are evaluated against held-out tests and promoted only after explicit owner approval. Rollback remains available.

## Safety and operations

- Do not collect raw transcripts by default. Any future example-based learning must show the exact content and obtain separately scoped consent.
- Provide visible status, pause/resume, export and deletion controls.
- Never train on secrets, credentials, sensitive personal data, unlicensed material or unreviewed content.
- Keep training and inference budgets separate. Training must not block conversations.
- Model-generated lessons cannot grant permissions, change security policy or add tools.
- Local PC and OCI workers share job contracts but keep credentials, data and model caches isolated.

## Implementation status

The experience ledger is an isolated foundation. It is not yet wired into the conversation or task lifecycle, does not schedule training, does not create fine-tuning datasets and does not launch LoRA/QLoRA jobs. Do not describe Yuki as continuously self-training until those independently governed components and end-to-end tests exist.

## Owner consent and local CLI

The local CLI exposes explicit owner-scoped controls without starting an inference provider:

```bash
yuki learning status
yuki learning consent enable local-learning --confirm
yuki learning consent enable model-training --confirm
yuki learning summary
yuki learning consent disable model-training --confirm
yuki learning consent disable local-learning --confirm
yuki learning delete --confirm
```

The permissions are persisted separately from saved-memory consent. Both default to false. Model-training consent alone does not write records; recording requires local-learning consent, and a record is marked training-eligible only when both are enabled. The local ledger is namespaced by the stable local owner identity. CLI deletion clears the structured experience ledger; it does not delete separately saved memory notes or previously exported datasets.

This is an owner-controlled storage/consent interface, not yet a task-completion integration. A task adapter must pass only an allowlisted task category, enumerated outcome and registered strategy ID. It must not pass prompt/response text, workspace paths, tool arguments, provider payloads or arbitrary model-generated metadata. The API and desktop must use their authenticated owner identity and the same service contract before offering equivalent controls.
The CLI also exposes `yuki learning insights`. It analyzes only the content-free per-task aggregates, uses a minimum sample threshold and a configurable failure-rate floor, and emits deterministic advisory recommendations. Partial outcomes are excluded from the failure denominator. It cannot invoke skills, change policies, write code or promote models.

## Optional task outcome hook

`automation.task_runtime.TaskRuntime` now accepts an optional `experience_recorder(actor_id, task_type, outcome, strategy_id)` callback. It is called only after the durable task completion/failure transition commits, and receives only fixed metadata. Callback exceptions are swallowed so optional learning telemetry cannot change the authoritative task result. The hook is not configured by default: the host must resolve the authenticated actor to the matching owner-scoped `OwnerLearningService`, which re-checks current consent before writing. Do not install a global/shared ledger callback that mixes owners. API/desktop task-runtime composition must be wired and tested before claiming automatic outcome capture is active.

## Authenticated API

The web launcher now composes `AuthenticatedLearningAPI` at `/v1/learning`. All routes require a valid Yuki bearer session and derive the owner solely from the authenticated user ID; clients cannot submit an owner ID.

- `GET /v1/learning/consent` — read the two independent permissions.
- `PUT /v1/learning/consent` — set one permission with `scope`, exact boolean `enabled`, and `confirm: true`.
- `GET /v1/learning/summary` — read the owner's aggregate-only ledger summary.
- `GET /v1/learning/insights` — receive deterministic advisory insights; execution is disabled.
- `DELETE /v1/learning/history` — delete the owner's ledger with `{"confirm": true}`.

The API is owner-isolated under the configured workspace. Each request constructs an owner-bound service; no global mutable owner context is shared. Consent reads and ledger writes are serialized against consent changes using the consent store's cross-process file lock, so a revocation that commits first prevents subsequent records. These endpoints do not create or execute training jobs.

## Local specialist task integration

The local worker factory now composes an `OwnerLearningService` using the stable local owner identity already used by the CLI. Its `TaskRuntime` callback is installed at construction. After a durable success/failure transition, the callback supplies only the fixed task category (`workflow`), outcome and strategy identifier; it discards the worker actor and resolves ownership from the local owner identity captured by the factory. The service re-checks the current consent state under the cross-process consent lock before writing.

With local-learning consent disabled (the default), successful and failed tasks create no learning records. Enabling local learning makes subsequent outcomes eligible for local aggregate learning. Model-training eligibility remains separately disabled unless the owner also enables model-training consent. Task results, step arguments, prompts and artifacts are never passed to the ledger.
