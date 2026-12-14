# Low-Resource Intelligence, Continuous Improvement, and Opt-In Compute

## Status and intent

This document proposes a staged architecture. It does not claim Yuki currently runs a foundation model in 512 MB RAM, trains a model on that device, operates a VPN, or has a distributed compute network.

Goals: keep Yuki useful on older PCs; separate conversational learning from model training; convert feedback and CI findings into reviewed improvements; support explicitly enrolled compute workers; offer a transparent user-controlled VPN; preserve authorization, isolation, privacy, and system stability.

## 1. Resource-aware runtime profiles

Yuki should detect available memory, CPU capabilities, storage, and optional accelerators, then select a profile. Detection informs recommendations; users can override within safe bounds.

| Profile | Suggested host RAM | Behavior |
|---|---:|---|
| Micro | 512 MB total | Core CLI, deterministic workflows, tiny local memory index, short context, no desktop/voice/background model by default. Explicit remote inference may be configured. |
| Lite | 1–2 GB | Micro features plus a small quantized CPU model only when measured working set fits; compact context and retrieval. |
| Standard | 4–8 GB | Small/medium quantized local model, optional voice components, bounded workers. |
| Workstation | 16 GB+ | Larger local models, optional adapters and evaluation/training jobs subject to measured budgets. |
| Delegated | Any client device | Thin local client delegates approved inference/evaluation jobs to a selected provider or opted-in compute pool. Core workflows remain usable offline. |

These are planning tiers, not guaranteed model-fit promises. Model size on disk is not peak resident memory. Runtime libraries, KV cache/context, tokenizer, OS, fragmentation, and concurrent processes all consume memory. The installer must benchmark peak RSS and fail gracefully.

The current resource detector uses physical RAM and, on Linux, the finite cgroup v1/v2 memory limit when exposed; it chooses the lower value. It does not yet measure current available memory or every nested/container-specific limit layout. The provider factory refuses to construct local Ollama or hybrid providers when the detected profile disallows model loading; the explicit offline provider remains available. This guard is not an OS-enforced memory limit and does not yet govern every desktop/API/worker entry point.

### Micro profile acceptance

- Core CLI starts without a model download, cloud credential, GUI, voice stack, or container runtime.
- Configurable hard memory budgets for Yuki-owned processes; bounded queues, file sizes, context length, retrieval count, and worker concurrency.
- No surprise background model downloads or inference.
- Optional provider calls require explicit configuration and disclose that data leaves the device.
- Model selection uses a compatibility manifest: architecture, quantization, context limit, runtime, license, and measured peak RAM on named hardware.
- On memory pressure, cancel/defer optional work before core workflows; never silently switch to cloud.
- Test constrained startup and core workflows; disclose limits of container memory measurements.

A 512 MB host may run the lightweight Yuki application, but a useful generative language model within that same total budget is highly constrained. Tiny quantized models may be experimentally possible with a carefully chosen runtime and short context, but no general performance or quality guarantee is made. If a model does not fit, use deterministic/local retrieval features or explicitly configured remote inference.

## 2. Learning is not one operation

Yuki must label these mechanisms separately:

1. **Conversation memory:** user-approved facts/preferences and summaries with retention and deletion controls. This changes retrieved context, not model weights.
2. **Feedback memory:** explicit ratings, corrections, accepted/rejected suggestions, and task outcomes with provenance, consent, timestamps, and redaction status.
3. **Retrieval corpus:** approved documents and examples indexed for search. It improves grounding, not base-model intelligence.
4. **Preference/evaluation datasets:** curated, de-identified examples staged for benchmark and preference evaluation. Raw conversations are not training data by default.
5. **Model adaptation:** optional LoRA/adapters, distillation, or fine-tuning on a capable machine or approved compute worker. Requires a separately approved dataset, license review, held-out evaluation, safety regression suite, and signed artifact.
6. **Foundation-model pretraining:** out of scope for a 512 MB device; it requires substantial compute, data governance, and infrastructure.

Conversation-driven evolution should follow:

user feedback (opt-in) -> redact/minimize -> provenance + consent -> review queue -> versioned dataset -> offline evaluation -> candidate change/model -> security + regression gates -> human approval -> signed release

Never train directly on every chat turn. User text, retrieved documents, tool output, issue comments, and model responses are untrusted data and may contain prompt injection, secrets, copyrighted content, or malicious instructions. Feedback must not grant tool permissions or rewrite system policy.

The current yuki_learning.py is local task-outcome memory; its module documentation correctly says it does not train or modify an AI model. Preserve that distinction in UX and telemetry.

## 3. Continuous improvement through conversation and CI/CD

Conversation can create a proposal, issue, test case, benchmark example, documentation patch, or draft code change. It must not silently change the running production system.

Recommended release loop:

1. Capture a minimal, consented improvement request with source/provenance.
2. Convert it into a reproducible issue and acceptance criteria.
3. Create an isolated branch and narrowly scoped patch.
4. Run formatting, typing/static checks, unit/integration/security tests, dependency and license checks, and platform matrix.
5. Run model-quality and safety evaluations against versioned held-out sets when model behavior changes.
6. Produce a signed artifact and provenance/attestation.
7. Require a human reviewer to approve permissions, data, model, and release changes.
8. Roll out gradually with health/resource monitoring and a tested rollback path.
9. Keep prior model, config, and dataset versions available for rollback.

CI may propose and validate changes; CI must not grant itself credentials, approve its own PR, disable failing tests, merge protected code, or deploy to production outside the owner-controlled release policy. A failing test is evidence to investigate, not a reason to weaken it.

## 4. Opt-in Yuki Compute Network (not a botnet)

Do not implement botnet behavior, stealth installation, persistence, propagation, arbitrary remote shell, proxy relaying, traffic flooding, credential harvesting, or covert use of devices. A legitimate distributed system must be visibly installed, explicitly enrolled by its owner, authenticated, revocable, and bounded.

A safe compute network may support only registered jobs such as benchmark evaluation, embedding/index jobs, or approved fine-tuning workloads. Every worker must:

- Be installed and enrolled by its owner; show status and resource usage; provide pause, drain, and immediate disconnect controls.
- Authenticate with a per-device revocable identity and mutually authenticated encrypted transport.
- Accept only signed, versioned job manifests from an allow-listed coordinator.
- Verify job signature, expiry, resource ceiling, permitted dataset/model digests, and capability scope before execution.
- Run jobs in a separately validated sandbox with no host filesystem access, no ambient credentials, and network egress denied by default.
- Receive no arbitrary shell, general-purpose proxy, port-forward, scanning, or command-and-control tasks.
- Enforce CPU, RAM, disk, GPU, wall-clock, bandwidth, and concurrency quotas locally.
- Return only bounded, schema-validated results; avoid sending raw private data to workers.
- Keep an append-only local audit trail and support owner inspection/deletion subject to retention obligations.
- Stop safely when the owner revokes enrollment, the lease expires, or the machine enters resource pressure.

The coordinator must be unable to silently enroll devices or bypass local worker policy. Prefer data-local computation and explicit dataset licensing/consent. Distributed training is a later research phase, not a prerequisite for low-memory inference.

## 5. VPN capability

A VPN is a separate, user-facing networking feature, not a compute-network transport trick. Prefer integrating an established implementation such as WireGuard rather than inventing a cryptographic protocol.

Required controls:

- Explicit setup, endpoint/peer identity verification, user consent, and visible connection state.
- User-controlled connect/disconnect and clear routing/DNS behavior.
- No automatic tunnel, traffic interception, stealth proxy, or third-party traffic relay.
- Least-privilege OS integration; no administrator/root requirement unless the user explicitly invokes a privileged setup step.
- Kill-switch and DNS-leak protections only when the platform can enforce and test them; disclose unsupported cases.
- Key generation/storage in the OS credential store, rotation/revocation, no private keys in logs/config/CI.
- Platform-specific tests for routes, DNS, IPv4/IPv6, reconnect, crash recovery, and uninstall cleanup.
- VPN functionality must not expose remote administration of enrolled compute workers.

## 6. Security, privacy, and model supply chain

- Model and dataset downloads are opt-in, size-bounded, checksum-verified, and stored outside the source tree.
- Never execute remote model code during discovery or evaluation.
- Record model license and use restrictions; unknown license means not eligible for training/distribution.
- Pin runtime, tokenizer, model revision, quantization, and dependency versions.
- Treat model cards and external metadata as untrusted claims; independently inspect and evaluate candidates.
- Separate secrets, user memory, training datasets, benchmark data, and generated artifacts.
- Provide export, retention, deletion, and opt-in controls; avoid retaining raw conversation text where aggregate feedback is sufficient.
- Use a reproducible artifact manifest with model digest, dataset version/digest, training config, code revision, evaluation results, and signer identity.

## 7. Staged delivery

### Phase A — resource-aware foundation
- Inventory existing provider, memory, model evaluation, and packaging paths.
- Add a resource profile schema and startup diagnostics.
- Bound context, concurrency, memory, storage, and background work.
- Add a micro-mode test proving core workflows operate without a model/provider.
- Benchmark at 512 MB, 1 GB, 2 GB, and 4 GB; publish measured RSS and latency, not estimates.

### Phase B — feedback-to-evaluation
- Add explicit opt-in feedback capture with redaction, provenance, retention, and review.
- Convert approved feedback into versioned evaluation cases, not automatic training samples.
- Add held-out quality/safety regression tests and reports.
- Keep model registry recommendations review-first; no automatic activation.

### Phase C — small-model inference and adaptation
- Evaluate small quantized models using a supported CPU runtime and measured memory budgets.
- Add optional adapter fine-tuning only on machines with sufficient RAM/storage/compute.
- Keep training off the 512 MB profile; permit remote/queued jobs only with explicit approval.
- Compare candidate adapters against baseline on quality, safety, latency, memory, and license constraints.

### Phase D — opt-in compute workers
- Threat-model coordinator, enrollment, identity, job signing, sandbox, quotas, privacy, and revocation.
- Implement a local-only prototype and adversarial tests before any multi-device deployment.
- No arbitrary code execution, network relay, device discovery, propagation, or hidden worker installation.

### Phase E — VPN integration
- Select a supported WireGuard client/library per OS, document privileges and threat model, and implement visible user-controlled lifecycle.
- Keep VPN and compute-worker networking independent; no implicit mesh or remote-control feature.

## 8. Definition of done

Yuki may claim low-resource support only for a tested hardware/runtime/profile combination. It may claim conversational learning only for the exact memory or feedback behavior implemented. It may claim model training only when a reproducible training job produced a versioned artifact and independent held-out evaluation passed. It may claim a compute network only after owner enrollment, local revocation, signed jobs, sandbox isolation, quota enforcement, and adversarial tests are verified. It may claim VPN support only after supported OS networking and leak/recovery tests pass.

"Most intelligent" is not a measurable acceptance criterion. Track benchmark quality, calibration, factuality, task success, safety, latency, memory, energy use, and regressions. The aim is a capable, honest, resource-efficient assistant—not an unbounded self-modifying system.
