# Local model runtime roadmap

## Purpose

This note records implementation ideas learned from [AirLLM](https://github.com/lyogavin/airllm) and defines a safe way to evaluate them in Yuki. It is an architecture proposal, not a commitment to bundle AirLLM or enable local inference by default.

## What AirLLM demonstrates

AirLLM's current README and implementation illustrate several useful techniques:

- **Layer-wise weight streaming:** load one model layer, move its weights to the execution device, run it, then release those weights before the next layer.
- **Bounded prefetch:** use a single background worker to load the next layer while the current layer computes. Its implementation explicitly limits pinned host-memory use because two large layers can otherwise consume substantial locked RAM.
- **Architecture adapters:** inspect model architecture metadata and route to a generic implementation or a narrowly scoped adapter for non-standard model layouts.
- **Selective tensor loading:** for sparse/MoE models, load only the expert tensors needed by the current routing decision rather than materializing every expert.
- **Measurement before tuning:** expose profiling for disk loading and compression separately, making it possible to identify the actual bottleneck.

These are implementation techniques, not guarantees that a given model, device, or workload will achieve the memory and speed figures in the project README.

## Recommended Yuki design

### 1. Provider boundary first

Define a narrow local inference provider contract independent of task orchestration:

- inspect capabilities and resource requirements;
- load a pinned model revision;
- generate from a bounded request;
- stream output/cancellation where supported;
- report measured resource and latency telemetry;
- close/release model resources deterministically.

Keep remote model providers and the existing task runtime behind the same orchestration boundary. A local runtime must not gain task authorization, lease ownership, or tool permissions merely because it can generate text.

### 2. Resource-aware admission

Before loading or dispatching, estimate and then measure:

- free host RAM and disk space;
- available accelerator memory and device type;
- model weight footprint, quantization, context length, and KV-cache estimate;
- concurrent generations and prefetch buffers;
- configured per-worker and global resource budgets.

Admission should fail closed or queue work when estimates exceed configured budgets. Runtime measurements should update telemetry, not silently expand resource limits.

### 3. Verified model artifact cache

Use immutable cache entries keyed by model identifier, exact revision, format/quantization, and relevant runtime version. Verify manifest and file hashes before loading. Apply quotas, bounded retention, explicit operator-controlled deletion, and safe path handling. Never delete a source checkpoint as an implicit side effect of cache conversion.

### 4. Optional streaming and prefetch

Treat layer streaming as an optional backend capability, not a requirement of the provider interface. Start with sequential loading. Add one-layer-ahead prefetch only after profiling demonstrates a benefit and after a strict host-memory budget is enforced. Pinned memory must be bounded and fall back safely when allocation fails. Cancellation and provider shutdown must join prefetch work and release buffers.

### 5. Explicit model compatibility policy

Architecture discovery can select an adapter, but it must not automatically execute arbitrary model repository code. A trust_remote_code-style behavior requires an explicit trusted-model policy, pinned immutable revisions, supply-chain review, and isolation appropriate to the deployment. Unknown architectures should be rejected or routed to a separately approved generic backend.

### 6. Observability and benchmarks

Record bounded, non-sensitive metrics: model/revision identifier, backend, load duration, first-token latency, tokens per second, peak RAM/VRAM, cache hit/miss, prefetch effectiveness, and failure category. Do not log prompts, generated content, credentials, or raw model files.

Benchmark representative Yuki workloads across CPU, CUDA, and supported Apple hardware before choosing defaults. Compare sequential loading, prefetch, quantization, and remote inference using the same model revision and workload.

## Phased implementation

1. **Now:** document the provider boundary and resource-admission requirements; inventory existing Yuki model-provider abstractions before introducing another one.
2. **Next:** add a capability-reporting local provider interface and a no-model fake provider for orchestration tests.
3. **Then:** implement resource estimation/admission and telemetry with deterministic unit tests.
4. **Later:** add one optional local backend (Transformers first, AirLLM as an experimental adapter) behind an extra dependency and explicit deployment configuration.
5. **Only after benchmarks:** add streaming, bounded prefetch, quantization, or expert-selective loading where measured workloads justify the complexity.

## Non-goals and safety boundaries

- Do not make AirLLM a mandatory Yuki dependency.
- Do not enable local model downloads or model code execution implicitly during API or worker startup.
- Do not let model output grant permissions, approve tasks, alter leases, or bypass human review.
- Do not infer hardware availability from model names or configuration claims; inspect the host at runtime.
- Do not treat README performance numbers as Yuki benchmarks.