# Yuki implementation language and learning architecture

**Status:** engineering policy and staged adoption plan; not a claim that every backend is implemented.

## 1. Canonical ownership

Python is the canonical language for Yuki's application semantics: API routes, authenticated conversation lifecycle, task orchestration, specialist governance, memory and knowledge policy, consent-aware learning, provider adapters, audit contracts and release tooling. Keep these contracts testable without optional accelerator toolchains.

TypeScript owns the web workspace, desktop/web presentation, and generated or hand-maintained API client contracts. It must not become an alternate authorization or task-state authority.

Rust is the preferred implementation language for native companion components where a smaller deployable binary and explicit ownership improve the security boundary: Windows credential-store integration, local IPC, constrained filesystem/process adapters and device identity. Rust components must expose narrow versioned protocols; they do not receive ambient authority merely because they are native.

## 2. Optional compute backends

| Technology | Intended boundary | Enablement gate |
|---|---|---|
| C++ | Stable native libraries and CPU/GPU runtime integration | Profiled bottleneck, ABI contract, packaging and security review |
| CUDA C++ | NVIDIA-specific kernels and local inference acceleration | Supported GPU matrix, deterministic correctness tests, benchmark and fallback |
| Triton | GPU kernel specialization | Reproducible GPU CI and measured end-to-end improvement |
| JAX | Research, numerical evaluation and optional local optimization | Reproducible experiments, data governance and evaluation suite |
| Mojo/MAX | Experimental local acceleration backend | Mature toolchain, pinned artifacts, reproducible deployment and benchmark |

These are optional adapters, not dependencies of the core app. The application must remain usable when CUDA, Triton, JAX, Mojo/MAX or a compatible GPU is absent. Do not create duplicate sources of truth for task, memory, consent or authorization state in native backends.

## 3. Learning without mandatory foundation-model training

Yuki can become more useful over time through consented, auditable adaptation of:
- owner preferences and response constraints;
- structured task outcomes and explicit feedback;
- approved long-term memories and provenance-bound Knowledge retrieval;
- reusable plans and tool recipes with versioning and evaluation;
- provider/worker reliability observations and bounded routing decisions.

These mechanisms update context, retrieval and workflow strategy—not foundation-model weights. They do not imply AGI or ASI. A fixed model does not become generally superintelligent merely because it stores conversation history.

Foundation-model fine-tuning is a separate, optional pipeline. It requires distinct explicit model-training consent, data minimization, source provenance, dataset review, held-out evaluation, safety tests, rollback and an approved release. No silent online training or production weight mutation.

## 4. Engineering contract for every optional backend

Each backend must supply:
1. A versioned Python-facing protocol and strict input/output schemas.
2. Explicit feature flag and deterministic CPU/provider fallback.
3. Pinned compiler, SDK, runtime and dependency versions.
4. Resource limits, cancellation, timeouts and bounded output.
5. Reproducible correctness tests and benchmark methodology.
6. Supply-chain/SBOM and license review.
7. Cross-platform packaging and uninstall/rollback behavior.
8. A documented threat model and authorization boundary.

Do not add a language to a production install merely to satisfy a technology checklist. Adopt it only when a measured requirement justifies the extra build, support and security surface.

## 5. Release rule

No language/backend is production-enabled by documentation or a catalog entry. It is enabled only after implementation, exact-commit CI, packaging, supported-platform tests, operational telemetry and release approval. Python remains the dependency-light control plane; optional compute/native components remain replaceable accelerators.
