# Compute and continual-learning architecture

**Status:** architecture and staged implementation plan. This document does not claim that all listed runtimes are implemented or that Yuki has AGI/ASI.

## Goals

- Keep one Yuki application, identity, policy layer and durable task model.
- Let everyday conversations and task outcomes improve usefulness through consent-aware memory, retrieval, preference signals and versioned skills.
- Avoid requiring task-specific fine-tuning for ordinary adaptation.
- Use specialized languages and accelerators only where profiling demonstrates a measurable benefit.
- Keep a reliable Python-only baseline so optional native components cannot prevent installation or startup.

## Language and runtime boundaries

| Technology | Intended responsibility | Integration boundary | Default status |
|---|---|---|---|
| Python | CLI, API, orchestration, providers, memory, skills, policy, task lifecycle and evaluation | Canonical application/runtime contracts | Required |
| TypeScript | Web/desktop web UI, operator console and client-side workflows | Authenticated API; no duplicate business rules | Optional UI build |
| Rust | Small security-sensitive services, high-throughput parsers, bounded local workers or native extensions | Versioned JSON/Protobuf/FFI contract; explicit ownership and error mapping | Optional native extension |
| C++ | Mature native libraries, CPU kernels and interoperability with CUDA | Narrow extension ABI; Python fallback | Optional |
| CUDA C++ | GPU kernels for profiled operations such as fused transforms or specialized inference support | Explicit GPU backend interface; CPU fallback and capability detection | Optional GPU extra |
| Triton | Experimental/high-value GPU kernels with benchmark coverage | Kernel package selected by backend registry; compile/cache limits | Experimental |
| JAX | Numerical research, differentiable optimization, experiments and evaluation | Offline research package; export only reviewed artifacts | Development/research extra |
| Mojo / MAX | Experimental high-performance inference and tensor execution | Isolated adapter behind provider/compute contract | Experimental; never required |
| C++ CPU libraries | Vector search, compression and numerical primitives where proven useful | Stable native library interface and pinned ABI | Optional |

Do not make every language a dependency of the base installation. Each native backend needs:
- A documented supported OS, CPU architecture, Python ABI and compiler/toolchain matrix.
- Reproducible build instructions and pinned versions.
- Feature detection and a clear unavailable status.
- A tested Python/CPU fallback where practical.
- Input size, memory, concurrency and execution-time bounds.
- Supply-chain scanning, SBOM coverage and signed release artifacts.
- Benchmarks against the simplest existing implementation.

## Runtime layout

The Python application remains the control plane:

1. main.py lazily dispatches into yuki_cli.py.
2. The CLI/API/desktop surfaces compose the same application services.
3. Core services own identity, consent, memory, planning, task state, approvals and audit.
4. Provider and compute registries choose an explicitly installed backend.
5. Native workers receive typed, bounded inputs and return typed results. They do not receive credentials or bypass authorization.
6. Backend crashes/timeouts are isolated and reported; the Python runtime remains available.

Current implementation: `core/compute/backend.py`, `core/compute/python_backend.py` and `tests/test_python_similarity_backend.py` provide a typed similarity-backend contract and a dependency-free CPU cosine-ranking baseline with finite-value, dimension, deterministic-order and total-work bounds. This is vector math only; it is not yet wired into Knowledge Core retrieval or any model provider.

Suggested future package boundaries (create only when a real implementation is ready):
- core/compute/: backend contracts, capability detection, resource budgets and dispatch.
- core/compute/python/: deterministic CPU reference implementations.
- core/compute/rust/: optional Rust extension adapters.
- core/compute/cpp/: optional C++ CPU extensions.
- core/compute/cuda/: optional CUDA implementation.
- core/compute/triton/: experimental Triton kernels.
- research/jax/: offline experiments, numerical prototypes and benchmark harnesses.
- research/mojo/: isolated Mojo/MAX experiments.
- ui/: TypeScript interface and generated API client; backend policy stays server-side.
- evaluation/: task benchmarks, retrieval metrics, calibration and performance tests.

Do not create empty folders or placeholder modules merely to make the tree look complete. Add a package when its contract, implementation, tests and owner are ready.

## Learning from daily use without retraining every time

A useful distinction:

- **Contextual adaptation:** use relevant current conversation context.
- **Memory:** retain selected, owner-scoped facts or summaries with provenance, correction, expiry and deletion.
- **Preference learning:** record explicit feedback about strategies or outcomes when the owner has opted in.
- **Procedural learning:** convert a successful workflow into a versioned skill, then evaluate it on held-out examples before use.
- **Model training:** change model parameters. This is not performed by the above mechanisms.

The first four mechanisms can make Yuki more personalized and capable without updating foundation-model weights after each conversation. They still rely on a capable pretrained model, and they do not guarantee correct generalization to unseen tasks.

### Safe event-to-learning pipeline

1. A conversation or task completes.
2. The runtime records only the minimum permitted outcome metadata; raw prompts, responses, files and secrets are excluded by default.
3. The owner explicitly enables the relevant learning scope. Local learning and future model-training eligibility are separate consent scopes.
4. Feedback is stored in an owner-scoped, bounded ledger with provenance, timestamps, retention and deletion behavior.
5. Candidate preference/skill changes are derived offline; they do not directly change live routing, permissions or model weights.
6. A held-out evaluation compares the candidate with the current baseline, including regressions, privacy and latency.
7. A human approves a versioned, reversible promotion.
8. Consent revocation blocks new writes first, then triggers deletion and verified cleanup across derived stores and backups.

Never treat silence, a thumbs-up to one answer, or a broad goal as consent to retain all conversation content or train a model.

### Learning signals and evaluation

Use explicit, typed signals:
- Outcome: success, failure, cancelled, unknown or user-corrected.
- Strategy: registered strategy ID, not free-form prompt text.
- Preference: preferred/rejected strategy plus a fixed comparison criterion.
- Skill candidate: versioned contract, preconditions, examples, provenance and required capabilities.
- Quality: independently checkable task acceptance criteria.

Measure:
- Task success and user correction rate.
- Cross-domain held-out skill transfer.
- Retrieval precision/recall and memory usefulness.
- Calibration and abstention quality.
- Regression rate after candidate promotion.
- Latency, cost, memory and compute consumption.
- Consent revocation and deletion completeness.

Do not label a task successful solely because the model says it succeeded. Use observable results and user confirmation where required.

## GPU and numerical acceleration strategy

Start with a correct CPU implementation and benchmark it. Add GPU/native acceleration only when:
- The workload is compute-bound rather than network or database-bound.
- Data transfer and kernel launch overhead do not erase the speedup.
- Batch size, throughput and tail latency improve on representative workloads.
- Memory use, precision and determinism are acceptable.
- CPU fallback and cross-platform behavior remain tested.

Do not use CUDA/Triton for ordinary API orchestration, SQLite access, small prompt assembly or latency-bound network calls. Keep model inference in provider adapters; a GPU kernel is not a substitute for model weights.

## Delivery order

1. Reconcile and integrate the consent-aware learning work from PR #1595 with the canonical runtime; verify exact-head CI and account deletion boundaries.
2. Add benchmark harnesses and task outcome contracts before changing retrieval or planning algorithms.
3. Extend and benchmark the existing stable compute-backend protocol and CPU reference path; wire it into retrieval only after authorization filtering and retrieval-quality tests are in place.
4. Profile vector retrieval, ranking, parsing and inference workloads; select one native acceleration target based on evidence.
5. Prototype JAX/Triton/CUDA/Mojo independently, with reproducible experiments and no production auto-promotion.
6. Add Rust/C++ only for a specific measured bottleneck or isolation boundary.
7. Add TypeScript UI through the authenticated API, keeping business rules and permissions server-side.
8. Promote any backend or learned skill through review, security checks, exact-release CI and rollback.

## Non-goals and hard boundaries

- No automatic foundation-model training or weight updates from live conversation history.
- No unrestricted self-modifying code or self-installing native modules.
- No native extension may bypass policy, consent, owner scoping, audit or task approvals.
- No automatic cloud upload of local-only content.
- No requirement for CUDA, JAX, Triton, Rust, C++ or Mojo to run the base assistant.
- No claim of AGI/ASI without independently reproducible evidence across broad, held-out capability evaluations.
