# Consent-aware learning

Yuki separates local adaptation signals from model-training eligibility. Neither permission is inferred from ordinary use.

## Separate permissions

- **Local learning** permits recording a small structured task outcome signal (task category, success/failure, strategy identifier and timestamp).
- **Model-training eligibility** is a separate opt-in and can be enabled only while local learning is enabled.
- Missing, malformed or unavailable consent state means no record is written.

The ledger never copies prompts, assistant responses, task definitions, results, file contents, artifacts or conversation transcripts. The first integration records only workflow outcome signals after a durable task completion/failure transition. Ledger failures do not roll back or misreport the committed task.

## Owner controls

Authenticated web API and desktop Learning tab:
- GET /v1/learning/consent
- PUT /v1/learning/consent with exactly {"local_learning": true|false, "model_training": true|false, "confirm": true}
- GET /v1/learning/summary returns aggregate counts only.
- GET /v1/learning/insights returns deterministic minimum-sample recommendations from those aggregates.
- DELETE /v1/learning with {"confirm": true} deletes the current owner's experience ledger.

The service hashes owner IDs before using them in storage paths and consent records. Each owner has a separate ledger. Mutation endpoints are rate-limited. Consent defaults off. Deletion remains available regardless of current consent.

## Insights and limits

learning.insight_engine.analyze_experience_summary creates deterministic recommendations from aggregate counts only. It has minimum-sample and failure-rate gates. Recommendations are advisory data, never instructions or authorization. It cannot modify models, permissions, skills or code.

This is **not continuous model training**. The ledger does not create a training dataset, schedule LoRA/QLoRA jobs, alter active model weights or promote a candidate model. A future training pipeline requires separate dataset provenance, license/privacy review, held-out evaluation, resource isolation, owner review and rollback.

## Storage and operations

The ledger is privacy-minimizing structured JSON protected by Yuki's private directory helper, atomic replacement and cross-process file locks. It is not encrypted independently. Protect the containing workspace and backups; Windows DACL enforcement and race-resistant path pinning remain release blockers.


Desktop now injects the same owner-learning service into its task runtime and exposes explicit controls in the Learning tab. The specialist worker passes its verified task owner separately from its service actor; TaskRuntime compares that owner to the persisted task owner hash before recording an outcome. This prevents worker service identities from collapsing multiple users into one learning ledger. The hosted TaskRuntime remains mutation-disabled by default.

The insight engine validates that task-category aggregates reconcile exactly with the top-level outcome counts and total before producing recommendations. Unknown outcome fields, incomplete task aggregates, boolean-as-integer counts, and inconsistent totals are rejected; this is an integrity check on aggregate evidence, not a claim that the underlying ledger is tamper-proof.

## Explicit human feedback

Authenticated users may submit content-free structured feedback through POST /v1/learning/feedback with task_type, outcome and a 1–5 rating. The endpoint accepts no free-text comments, prompt, response or task artifact. It requires prior local-learning consent, records only in the authenticated owner's ledger, and marks the signal model-training-eligible only when the owner separately enabled model-training consent. Aggregate summaries expose rating count, average rating and a 1–5 distribution without exposing individual records. This is a human-feedback capture mechanism, not RLHF: Yuki does not currently build preference pairs, train a reward model, run PPO/DPO/other preference optimization, or promote updated model weights.
