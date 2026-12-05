# Yuki Parameter-Efficient Fine-Tuning Architecture

Status: architecture contract; implementation is incremental. This document does not claim that Yuki currently trains or promotes LoRA/QLoRA adapters.

## Product objective

Yuki should manage an owner-controlled model improvement lifecycle for supported local and hosted model providers. Initial methods:

- **PEFT** as the integration family and adapter lifecycle abstraction.
- **LoRA** for low-rank trainable adapters while freezing base model weights.
- **QLoRA** for adapter training against a quantized base model where hardware and backend support it.

The first deliverable is a reliable, inspectable training pipeline—not an unrestricted self-modifying agent. JARVIS may plan and delegate bounded training tasks, but specialist agents cannot approve datasets, exceed owner resource budgets, or activate a model.

## Runtime boundaries

Keep model training out of the interactive conversation process. A dedicated training worker consumes an owner-approved, immutable training job manifest. It runs in an isolated local or OCI environment and reports progress and artifacts through a narrow authenticated result channel.

The control plane owns owner identity, consent and approval decisions; dataset provenance, privacy classification, license and retention; base-model identity, revision and license review; training configuration and resource budgets; job state, cancellation, audit events and idempotency; artifact hashing, signing, evaluation and promotion decisions.

The training worker owns loading the pinned base model and tokenizer; applying a validated PEFT configuration; running the bounded training loop; saving adapter-only artifacts and metrics; and returning a manifest and checksums.

The worker receives no general-purpose shell, network, cloud credentials, owner signing keys, or unrestricted tools. Network access is disabled by default. If a backend requires downloads, artifacts must be fetched by a separate allow-listed staging service and pinned by revision and digest before the job begins.

## Supported training modes

| Mode | Trainable parameters | Base model handling | Initial use |
|---|---|---|---|
| PEFT / LoRA | Adapter parameters | Frozen base weights | Default fine-tuning path |
| QLoRA | Adapter parameters | Quantized frozen base weights | Memory-constrained supported GPU jobs |
| Full fine-tuning | Most/all model weights | Full precision or mixed precision | Not in initial rollout; separate resource and risk review |

PEFT is the adapter framework, not a competing training algorithm. LoRA and QLoRA are configuration paths that use PEFT-compatible adapters.

## Immutable training job manifest

Every job binds:
- owner ID and unique idempotency key;
- base model repository, immutable revision, tokenizer revision and license evidence;
- dataset manifest digest, consent/provenance record and split manifest digest;
- training method (lora or qlora), PEFT type, target modules and validated hyperparameters;
- seed, sequence length, batch size, gradient accumulation, epochs/steps, learning rate and optimizer;
- precision/quantization settings, hardware profile and maximum GPU/CPU/RAM/disk/time budgets;
- trainer/container image digest, package lock digest and code revision;
- evaluation suite digest, output artifact policy and creation timestamp.

Reject mutable model tags, unpinned datasets, unknown licenses, unreviewed data, unsafe output paths, arbitrary Python callbacks, arbitrary package installation, unbounded steps, and unsupported target modules. Store only the manifest and safe metrics in the control plane; do not persist raw prompts, secrets or training examples in job logs.

## Dataset governance

Use existing annotation, provenance, consent and deterministic split foundations. A training dataset must be explicitly approved by the owner for the stated purpose. Apply secret and personal-data screening, license checks, deduplication, source attribution, retention limits and leakage-aware train/validation/test splits.

The test split is never used for gradient updates or hyperparameter selection. A dataset or manifest changing after approval invalidates the approval and requires a new job manifest. Data deletion must invalidate future jobs and follow artifact-retention policy; it cannot retroactively guarantee removal of information already learned by an adapter.

## Training lifecycle

1. Discover compatible base models, hardware, trainer backends and licenses.
2. Prepare a sanitized, deduplicated, consented dataset and deterministic split manifest.
3. Propose a LoRA or QLoRA configuration with a resource estimate and explicit objective.
4. Approve the exact dataset digest, model revision, configuration, resource ceiling and cost ceiling.
5. Stage pinned dependencies and base artifacts in an isolated worker environment.
6. Train with bounded resources, progress checkpoints, cancellation and structured metrics.
7. Package adapter-only weights, tokenizer/config metadata, provenance, manifest, package versions and SHA-256 digests.
8. Evaluate against held-out tests and the current production baseline.
9. Sign the artifact manifest and evaluation report with a Yuki-controlled signing identity; private signing keys never enter the trainer.
10. Review the candidate and its regressions. Promotion is an explicit owner decision.
11. Canary and roll back through a versioned model registry. Keep the previous active model and adapter available until the canary passes.

A successful training process is not evidence of model quality. A completed job never implies promotion.

## Evaluation gates

Compare the candidate with the current model on the same versioned evaluation suite. Include task quality and instruction-following; tool-call schema correctness and policy adherence; refusal and prompt-injection robustness; privacy leakage and memorization probes; regressions for core Yuki workflows; latency, throughput, VRAM/RAM and disk footprint; adapter/base-model compatibility and license checks.

Require minimum thresholds per task family, not only one aggregate score. Fail closed on missing evaluations, changed manifests, incompatible base revisions, signature failures or policy regressions. Human review is mandatory for the initial release.

## Windows PC and OCI execution

- **Windows PC:** keep the Yuki desktop/control plane native where practical. Use a separately managed training environment. For CUDA QLoRA workloads, WSL2/Linux is the preferred initial Windows path because quantization and GPU kernel support varies by library, driver and Windows release. Do not promise native Windows QLoRA until the exact stack passes hardware CI.
- **OCI:** run training in an isolated, short-lived GPU-capable worker only when a suitable instance is available and owner-approved. Keep the control plane and artifact registry separate from the worker. Use least-privilege IAM, private object storage, encrypted volumes, budget caps, egress restrictions and automatic cleanup.
- **CPU-only:** permit small LoRA experiments only when a validated backend and resource budget make them practical. QLoRA is not a guarantee of CPU feasibility.

Local training avoids per-token hosted inference fees, but hardware, power, storage, OCI GPU time, and model/data license obligations still apply.

## Initial implementation slices

1. Add typed PEFT/LoRA/QLoRA job configuration and strict validation without importing heavyweight ML libraries at application startup.
2. Add an optional training dependency extra and a capability probe for Python, PyTorch, Transformers, PEFT, Accelerate, Datasets and bitsandbytes versions.
3. Add a local dry-run planner that estimates resources and emits a canonical, digest-bound manifest without downloading or training.
4. Add an isolated trainer adapter that accepts only the manifest and staged artifact paths.
5. Add adapter artifact storage, hash verification and signed manifests.
6. Add held-out evaluation, candidate registry integration and explicit owner promotion.
7. Add Windows/WSL2 and OCI worker deployment profiles with real hardware CI.

## Security invariants

- Model output and training data are untrusted inputs.
- No training job starts without explicit owner approval of its exact immutable manifest.
- No trainer can approve itself, change Yuki permissions, rotate identities, access owner keys or promote its own output.
- No arbitrary Python code, plugins, remote scripts or shell commands are executed from a dataset or model card.
- No silent cloud fallback, unapproved downloads, hidden spend or automatic production activation.
- Every job, cancellation, artifact, evaluation and promotion decision is owner-scoped and auditable.
