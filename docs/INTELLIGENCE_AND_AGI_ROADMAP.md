# Yuki Advanced Intelligence and AGI/ASI Research Roadmap

**Status:** engineering and research roadmap. This document does not claim that Yuki is AGI or ASI.

## Product objective

Build Yuki as a reliable, private, advanced personal assistant whose trusted application layer owns identity, memory policy, planning state, model routing, permissions, approvals, audit and recovery. Foundation models are replaceable inference engines, not authorities for identity or side effects.

AGI and ASI are research concepts, not features enabled by a persona prompt, a larger agent count, more memory storage, or another programming language. No repository component establishes either capability. Yuki must report measured evidence, uncertainty and limitations rather than self-certify.

## Current engineering foundations

The repository already contains:
- A Python-first application and lightweight canonical `main.py` dispatcher.
- Provider adapters and a read-only intelligence status/catalog that explicitly report AGI/ASI as unassessed.
- Owner-scoped consent, structured task-outcome and preference ledgers, advisory strategy recommendations, and an authenticated learning API.
- Durable task/workflow state, bounded specialist profiles, authorization boundaries, audit records and worker recovery primitives.
- Owner-scoped memory foundations and retrieval adapters with consent checks.
- Evaluation and capability-readiness contracts that distinguish component presence from validated runtime capability.

These are foundations, not proof of end-to-end production readiness. The authenticated learning API records only bounded structured feedback; it does not train foundation-model weights. The full account-erasure lifecycle, distributed learning reconciliation and a user-facing feedback UI remain separate integration tasks.

## Engineering principles

1. **Model independence:** core commands, task state, authorization and recovery must not require a particular model.
2. **Capability-aware routing:** choose providers using measured quality, context fit, privacy, latency, resource budget and explicit user policy.
3. **No implicit cloud fallback:** private tasks remain local or fail clearly; cloud use requires explicit task-level authorization.
4. **Evidence-based claims:** distinguish configured, health-checked, inference-tested, benchmarked and production-accepted states.
5. **Safe autonomy:** model-generated plans and tool calls are untrusted proposals; authorization, approval and audit remain in trusted Yuki code.
6. **Human-directed adaptation:** memory, preference learning and model-training consent are separate. Revocation must propagate through derived data and backups.
7. **Reproducible evaluation:** model, routing and strategy changes require versioned held-out regression tests and rollback evidence.
8. **One canonical application:** compose modules through the Python runtime and `main.py`; do not create parallel application entrypoints or duplicate policy engines.

## Capability workstreams and measurable outcomes

| Capability | What to build | Evidence required |
|---|---|---|
| Learning | Consent-gated feedback, verified task outcomes, reversible strategy adaptation, optional offline training | Held-out improvement vs. no-feedback baseline, transfer success, regression rate, reproducibility |
| Memory | Short-lived context, owner-approved durable memories, provenance, freshness, conflict resolution and deletion | Retrieval precision/recall, citation accuracy, stale-memory rate, cross-owner leak rate, deletion verification |
| Processing speed | Bounded concurrency, cancellation, caching, model routing and optional accelerator kernels | p50/p95 end-to-end latency, throughput, CPU/RAM/VRAM, cost per verified task |
| Analysis and decisions | Explicit assumptions, evidence, alternatives, uncertainty, abstention and independent verification | Decision accuracy, calibration error, unsupported-claim rate, appropriate abstention, policy violations |
| Problem solving | Hierarchical planning, dependency tracking, specialist delegation, checkpoints and recovery | Held-out task success, plan validity, recovery rate, duplicate side effects, cost per verified task |
| Creativity | Divergent ideation followed by feasibility, originality, safety and factual review | Blind human ratings for novelty, usefulness, feasibility, originality and factuality |
| Human benefit | Accessibility, user-controlled automation, time saved and error reduction | Opt-in user-confirmed benefit, task completion delta, adverse outcomes and accessibility success |
| Robustness and oversight | Prompt-injection resistance, distribution-shift testing, safe interruption and audit | Independent red-team results, injection success rate, shutdown compliance, policy bypass rate |

Do not combine these metrics into a self-awarded AGI/ASI score. Report performance, breadth/generalization and autonomy ceiling separately. An improved benchmark score never grants broader production permissions.

## Learning from everyday use without continual foundation-model training

Yuki should become more personally useful through inspectable, owner-controlled adaptation:
- Retrieve only authorized conversation context, approved memories and knowledge sources with provenance.
- Store explicit corrections, preference comparisons and verified outcomes only under the applicable consent.
- Keep local-learning consent separate from model-training consent.
- Store structured task family, strategy ID, outcome and source-event identity—not raw prompts, responses or task artifacts by default.
- Adapt retrieval ranking, strategy recommendations and reversible configuration only after evaluation.
- Make recommendations advisory; current instructions, policy and user choices always take precedence.
- Provide inspection, correction, expiry, export and deletion controls for durable owner data.

The current authenticated learning API supports consent, structured ratings/corrections, pairwise preferences, summaries, insights and advisory recommendations. Source-event IDs make repeated submissions idempotent. These mechanisms personalize retrieval and task selection; they do not teach a frozen model new general knowledge or modify model weights.

Any future training pipeline must be separate and offline. Require explicit model-training consent, minimized and screened data, provenance/license review, immutable train/validation/test splits, reproducible runs, independent safety and quality evaluation, model cards, human promotion approval and rollback. Revocation must cover source records and eligible derived datasets.

## Memory and account erasure

Memory is not complete until its entire lifecycle is verified:
- Every durable record carries owner/workspace scope, provenance, sensitivity, timestamps, retention and deletion lineage.
- Conversation context, task state, durable memories, preference signals and indexed knowledge remain distinct data classes.
- Retrieval must enforce owner authorization, source verification and freshness before model context assembly.
- Erasure must fence active work, revoke sessions/credentials where appropriate, delete every registered owner data class, and record verifiable stage outcomes.
- Backups, caches, indexes, exports and derived datasets require explicit retention/deletion handling.
- Shared encryption keys must never be destroyed to simulate owner-scoped erasure.

The historical account-erasure implementation is a large multi-module integration and is not enabled merely because its branch exists. Recover it in small, tested stages against current main.

## Model routing and accelerator strategy

Python remains the required application/control-plane language. Additional runtimes are optional and must solve a measured problem.

| Technology | Intended responsibility | Adoption gate |
|---|---|---|
| Python | Application, orchestration, APIs, memory policy, planning, evaluation and ML integration | Default implementation |
| TypeScript | Web/desktop UI, typed client SDKs and operator console | Contract tests against authenticated server APIs |
| Rust | Secure parsers, local worker services and high-concurrency native boundaries | Stable protocol, fuzzing, cross-platform builds and lifecycle review |
| C++ | Native inference integrations and specialized low-level libraries | Upstream requirement or measured performance need |
| CUDA C++ | NVIDIA kernels and accelerator integrations | Profiled bottleneck, numerical parity, hardware matrix and CPU fallback |
| Triton | Fused GPU/tensor kernels | Benchmark against framework baselines across supported shapes |
| JAX | Isolated research, differentiable algorithms and offline experiments | Reproducible environment, provenance and bounded compute |
| Mojo/MAX | Experimental inference/kernel acceleration | Toolchain maturity, compatibility, support and reproducible benchmark |

Do not make every toolchain a mandatory dependency. Keep a tested reference implementation and safe fallback. Native modules must not own identity, secrets, permissions or task policy. Cross-process boundaries require versioned contracts, deadlines, cancellation, size limits, backpressure, structured errors and trace IDs.

## Delivery sequence

1. Finish current exact-head CI and resolve all regressions.
2. Complete authenticated learning API acceptance, feedback UI and consent/deletion lifecycle.
3. Complete account-erasure inventory, durable stage ledger, owner work fences and verified deletion adapters.
4. Finish memory provenance, conflict/staleness handling and end-to-end owner-isolation tests.
5. Complete provider health, timeout, cancellation, privacy-aware routing and degraded-mode acceptance.
6. Complete specialist activation, result verification, audit lifecycle and recovery across CLI, desktop and web.
7. Add reproducible benchmark runners for reasoning, learning, memory, planning, decisions, creativity, performance and human benefit.
8. Add model candidate promotion/rollback with independent evaluation and human approval.
9. Profile real workloads before introducing Rust, C++, CUDA, Triton, JAX or Mojo/MAX components.
10. Complete clean installation, backup/restore, security, release and operational acceptance on supported platforms.

Track implementation and regressions through existing issues and direct mainline commits. Do not create new pull requests for this work unless the owner changes that instruction.

## Release and research gates

A release is production-ready only after exact-commit tests pass on supported platforms, security and privacy boundaries are independently reviewed, fresh-install and upgrade paths are exercised, backups restore successfully, operational monitoring and recovery are tested, and known limitations are documented.

ASI research remains isolated from production authority. Candidate topics include scalable oversight, interpretability, uncertainty estimation, distribution-shift robustness, safe delegation and corrigibility. There is no validated engineering recipe for producing ASI. Research status, model confidence or benchmark scores must never grant production permissions.

## Useful read-only commands

```bash
python main.py intelligence status
python main.py intelligence benchmarks
```

These commands report local metadata and measurement contracts. They do not load a model, execute tools, train weights, promote candidates or classify Yuki as AGI/ASI.
