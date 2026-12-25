# Compute and continual-learning architecture

**Status:** staged engineering architecture. This document does not claim that Yuki has AGI or ASI.

## Runtime principles

- Python remains the required control plane for identity, consent, memory, planning, task lifecycle, policy, audit and orchestration.
- `main.py` stays a lightweight dispatcher; service composition and domain logic stay in their dedicated modules.
- TypeScript owns UI concerns and calls authenticated APIs; it does not duplicate backend authorization.
- Rust, C++, CUDA C++, Triton, JAX and Mojo/MAX are optional implementations selected only after profiling demonstrates a measurable benefit.
- Every optional native backend needs bounded inputs, resource limits, reproducible builds, supply-chain review, capability detection, a tested fallback where practical, and benchmark evidence.
- No native backend receives credentials or bypasses owner, workspace, consent, approval or audit boundaries.

## Compute contract

`core/compute/backend.py` defines a typed similarity interface. The standard-library Python implementation in `core/compute/python_backend.py` is the deterministic CPU reference for cosine ranking. It validates finite real inputs, rejects boolean and dimension-mismatched vectors, caps candidate count, dimensions, top-k and total vector work, and sorts ties by candidate index.

This module ranks vectors only. It does not embed text, retrieve documents, enforce ACLs, or decide which candidates may be disclosed. Callers must authorize and filter candidates before invoking it. It is not yet connected to Knowledge Core retrieval or model-provider inference.

Future adapters should preserve the same validation and ordering contract. GPU/native acceleration should be added only after representative benchmarks show that transfer and launch overhead do not erase the speedup.

## Learning from everyday use

Daily adaptation does not require updating foundation-model weights after each conversation. Yuki can improve through:
1. Working context scoped to the active task.
2. Owner-scoped memory with provenance, correction, expiry, consent and deletion.
3. Explicit preference feedback stored in a bounded ledger.
4. Versioned procedural skills with preconditions and required capabilities.
5. Offline evaluation on held-out tasks, regression checks and human-reviewed promotion.

Local-learning consent and model-training consent remain separate. Silence or ordinary conversation is not consent to retain all content or train a model. Candidate improvements must never silently change permissions, provider routing, live model weights or production code.

## Evaluation and release gates

Measure task success from observable outcomes, user correction rate, retrieval precision/recall, calibration, regression rate, p50/p95 latency, resource consumption, cost, consent revocation and deletion completeness. Do not promote a learned skill or accelerated backend without reproducible baseline comparisons, security review, exact-release CI and rollback.

AGI/ASI remain research goals. Claims require independently reproducible evidence across broad, held-out capabilities—not a persona prompt, agent catalog or unvalidated self-learning loop.
