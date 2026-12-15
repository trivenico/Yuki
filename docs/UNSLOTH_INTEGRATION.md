# Unsloth integration assessment

**Status:** architecture proposal; no Unsloth dependency or runtime integration is enabled.

## Executive decision

Use Unsloth as an **optional local model training and model-serving backend**, not as Yuki's agent framework or security boundary. Yuki already owns the application runtime, provider selection, task authorization, specialist coordination, memory consent, and guarded tool protocol. Those controls must remain authoritative regardless of which model serves a response.

Unsloth's public repository and documentation describe a local model workspace with inference, model downloads, OpenAI-compatible serving, fine-tuning, dataset workflows, evaluation/observability, and export/deployment. It supports LoRA/QLoRA and other training methods. It advertises support across Windows, Linux/WSL, macOS, and multiple accelerator backends. Hardware and model support must be verified for each pinned release and target machine.

## What Yuki should learn and adopt

| Capability | Yuki opportunity | Decision |
|---|---|---|
| Local model serving and OpenAI-compatible API | Add local inference without changing Brain or specialist orchestration | High priority: distinct local provider adapter; loopback-only cleartext HTTP, HTTPS for remote, reject redirects, no silent cloud fallback. |
| GGUF and quantized models | Run smaller models on consumer hardware | High priority: immutable model registry with revision, quantization, license, checksum, context and hardware requirements. |
| LoRA / QLoRA fine-tuning | Specialize tone, structured output and bounded task formats | Later and optional: offline SFT on explicitly approved, sanitized examples. |
| Dataset recipes and document ingestion | Build reviewed datasets from approved sources | Reuse Yuki consent and source authorization; never bypass Knowledge Core. |
| Training metrics and evaluation | Measure quality, regressions, latency, VRAM and tool-call correctness | Required before model promotion; compare candidate with current model on held-out suites. |
| GGUF export and inference engines | Deploy validated artifacts through llama.cpp, Ollama or another runtime | Later: each exported artifact is an immutable model release. |
| RL / GRPO / DPO | Improve specialist behavior with preference or reward data | Defer until reward design, anti-reward-hacking tests, consent and reproducible evaluation exist. |

## Target architecture

1. **Yuki remains the control plane.** main.py stays a small dispatcher. Provider lifecycle and model selection remain in the shared provider runtime. Specialist agents continue to use Brain, worker supervision, approvals and guarded tools.
2. **Local inference is a provider adapter.** A Yuki-owned adapter talks to a separately managed Unsloth/llama.cpp OpenAI-compatible endpoint. It does not import Unsloth's desktop application or launch arbitrary shell commands from model output.
3. **Training is an isolated, opt-in job.** A dedicated worker consumes an immutable reviewed dataset manifest and pinned base-model revision. It has bounded GPU/CPU/memory/time/disk quotas and no access to live user databases, credentials or unrestricted network.
4. **Data provenance is mandatory.** Every example records source, owner/workspace, consent basis, retention/deletion status, transformation version and reviewer. Private conversations and memory are excluded by default. Model-training consent is separate from memory consent.
5. **Promotion is a release workflow, not self-modification.** Candidate adapters are immutable artifacts with checksums, model/license metadata, training config, dataset manifest digest, evaluation report and approval record. Human-approved promotion updates a model registry pointer; rollback restores the prior immutable release.
6. **Inference never gains permissions from fine-tuning.** Model output remains untrusted. Tool authorization, workspace access, approvals, sandboxing and audit are enforced by Yuki after inference.

## Security and production requirements

- Pin Unsloth, Transformers, TRL, PyTorch, CUDA/ROCm and related dependencies to a tested compatibility set; isolate training extras from the default install.
- Review licenses for exact Unsloth components and dependencies before redistribution or bundling. The GitHub repository advertises both Apache-2.0 and AGPL-3.0 license files; do not assume one uniform license.
- Verify model-weight licenses separately from framework licenses.
- Do not expose local inference ports to LAN or the public internet by default. Remote access requires explicit authentication, TLS, network policy and rate limits.
- Do not pass Yuki secrets or unrestricted tool schemas to the model server.
- Use signed/checksummed artifacts, private storage, reproducible manifests and retention controls.
- Require quality gates for hallucination, refusal, prompt injection, structured-output validity, tool-call precision/recall, latency, resource use and privacy leakage.
- Keep training disabled unless a supported accelerator and storage budget are detected and the operator explicitly enables it.

## Delivery sequence

### Phase 1 — inference interoperability
- Implement LocalOpenAICompatibleProvider with loopback-only HTTP, optional authenticated HTTPS for remote deployments, redirect rejection, bounded request/response sizes, timeouts, model identity checks and cancellation behavior.
- Add provider config and doctor diagnostics; keep provider selection explicit and preserve no-cloud-fallback behavior.
- Test with a local mock HTTP server and one pinned llama.cpp/Unsloth-compatible server version.
- No Unsloth Python package is required in Yuki's normal installation.

### Phase 2 — model catalog and operations
- Add a local model registry for immutable model IDs, checksums, revisions, licenses, quantization, context limits, hardware requirements and endpoint health.
- Add download verification and disk-space checks; never execute downloaded model files.
- Document operator-managed Unsloth installation and serving rather than silently installing a GPU stack.

### Phase 3 — reviewed fine-tuning
- Add an optional training extra and isolated worker only after Phase 1 and data-governance gates pass.
- Build datasets only from explicitly approved sources and exclude private conversation content by default.
- Start with LoRA/QLoRA SFT; add DPO/GRPO only after reward and evaluation maturity.
- Require human approval for artifact promotion and retain rollback capability.

## Current Yuki boundary

Yuki already has a shared provider runtime and an Ollama adapter, so the safest first step is provider interoperability rather than adding Unsloth to requirements.txt. The current provider factory selects OpenAI, Ollama, a loopback-only llama.cpp adapter, Gemini CLI, Unsloth-compatible local inference, or hybrid. Its cloud-compatible adapter intentionally requires trusted HTTPS hosts; do not weaken that boundary to permit arbitrary local HTTP. A distinct local adapter should enforce loopback-only HTTP.

Knowledge Core and consent-aware learning do not authorize training on all stored data. Retrieval (RAG) and fine-tuning solve different problems: keep changing/private facts in authorized retrieval; use fine-tuning for stable behavior and task-format improvements.

## References

- Unsloth repository: https://github.com/unslothai/unsloth
- Unsloth documentation: https://unsloth.ai/docs
- Fine-tuning guide: https://unsloth.ai/docs/get-started/fine-tuning-llms-guide
- Inference and deployment: https://unsloth.ai/docs/basics/inference-and-deployment
- Hugging Face TRL integration: https://huggingface.co/docs/trl/unsloth_integration

This proposal is not evidence that Unsloth has been installed, integrated, benchmarked or security-reviewed in Yuki.


## Implemented provider slice (15 December 2026)

Yuki now has an opt-in `unsloth` provider selection backed by `providers/local_openai_compatible.py`. It reuses the shared OpenAI-compatible chat/tool-call/streaming protocol implementation while applying a separate endpoint validator that accepts only literal loopback IP addresses (HTTP or HTTPS). It rejects hostnames, non-loopback addresses, URL credentials, query strings and fragments. This intentionally avoids weakening the cloud adapter's HTTPS and trusted-host policy.

Configuration:

```yaml
provider: unsloth
unsloth_model: your-served-model-id
# Optional; defaults to http://127.0.0.1:30000/v1
unsloth_base_url: http://127.0.0.1:30000/v1
```

Set `YUKI_UNSLOTH_MODEL` / `YUKI_UNSLOTH_BASE_URL` to override those values. Configure `YUKI_LOCAL_OPENAI_API_KEY` through the deployment secret manager; Yuki requires an explicit key rather than assuming the local endpoint is unauthenticated. No model server or GPU package is installed by Yuki, and this provider does not perform training. It is not enabled by default and does not fall back to cloud. The provider factory tests cover selection, explicit model configuration, missing credentials, and endpoint rejection. These changes are awaiting exact-head CI results; they are not yet release-certified.
