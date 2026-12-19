# Yuki intelligence, adaptation and accelerator roadmap

**Status:** engineering direction and acceptance criteria; not a claim that Yuki currently has AGI or ASI.

## Product objective

Yuki is a private, owner-scoped personal assistant with one logical identity across the Windows companion and OCI-hosted control plane. The control plane owns durable conversations, task state, authorization, approvals, scheduling, audit and cloud-safe execution. The Windows companion owns local UI, device-specific integrations and explicitly local-only data. Both surfaces use versioned APIs and domain events; they do not replicate SQLite database files.

## Intelligence without routine model retraining

Daily conversations and completed tasks can improve Yuki's usefulness without changing foundation-model weights. The supported adaptation loop is:

1. Capture only consented, policy-eligible preference and task-outcome signals.
2. Derive owner-scoped preferences, approved memories, retrieval indexes and reusable task plans.
3. Retrieve relevant evidence with provenance and current authorization on each use.
4. Recommend a bounded strategy, specialist or tool using measured outcomes and policy constraints.
5. Record the outcome with stable source-event identity so retries are idempotent.
6. Evaluate changes against held-out task sets, safety regressions and user corrections; roll back degraded strategies.

This is context, retrieval and policy adaptation. It is not online foundation-model weight training and does not transform a fixed model into AGI or ASI. Model weights remain unchanged in ordinary operation.

Any future fine-tuning must be a separate, explicit opt-in pipeline: approved data scope, provenance, privacy review, dataset versioning, de-identification where appropriate, held-out evaluation, safety testing, signed model artifacts, human release approval and rollback. No silent online weight updates.

## Runtime and language boundaries

| Technology | Intended responsibility | Adoption gate |
|---|---|---|
| Python | Canonical orchestration, APIs, task runtime, memory, policy, evaluation and provider adapters | Primary implementation; typed contracts and deterministic tests |
| TypeScript | Desktop/web UI, companion experience and operator consoles | Versioned API schemas, accessibility and UI regression tests |
| Rust | Narrow native boundaries for secure local execution, OS integration and resource-sensitive services | Threat model, FFI contract, platform builds and fuzz/regression tests |
| C++ | Specialized native kernels or vendor runtime integration | Profiling proves a bottleneck; stable ABI and benchmark evidence |
| CUDA C++ | NVIDIA GPU kernels for supported inference/embedding workloads | Optional GPU capability, correctness parity and measured speedup |
| Triton | GPU kernel experiments and deployable kernels where it beats maintained alternatives | Reproducible benchmarks, supported hardware matrix and fallback |
| JAX | Research/evaluation and selected accelerator workloads | Version-pinned environments, deterministic evaluation and explicit deployment adapter |
| Mojo/MAX | Experimental or optional accelerated inference path | Toolchain maturity, reproducible build, numerical parity and CPU fallback |

The repository should not require every toolchain on every developer machine or production host. Python remains the reference implementation. Accelerators are optional backends behind versioned interfaces, selected by capability detection and benchmarks. Every accelerated path needs a deterministic CPU/reference fallback; no backend may bypass authorization, audit, data-scope or approval checks.

## Research toward more general intelligence

AGI/ASI is a research aspiration, not an implementation milestone that can be promised by adding languages, agents or memory. Yuki can be made more capable through measurable improvements in planning, tool use, retrieval, long-horizon task state, uncertainty handling, self-evaluation and human-directed learning. Each capability must have a bounded scope, benchmark, failure policy and audit trail.

Research work must remain isolated from production authority. No unrestricted self-modification, privilege escalation, autonomous production deployment, credential access or online model-weight mutation. Any new capability is gated by explicit owner approval and least-privilege policy.

## Production acceptance gates

- Owner isolation and explicit local/cloud/device data scopes are enforced end to end.
- Device and workload identity are cryptographically authenticated, not caller-supplied labels.
- Durable task transitions, leases, idempotency and uncertain external outcomes are tested under crash/restart.
- Local-only data never enters cloud logs, model prompts, telemetry or backups.
- Deletion and retention are verified across every configured storage destination.
- PostgreSQL role separation, TLS identity, migration lifecycle and backup/restore are integration-tested.
- Windows companion and OCI runtime have independent and end-to-end acceptance suites.
- Dependency pinning, SBOM, secret scanning, vulnerability review and signed release evidence are enforced.
- Performance claims include reproducible workload, hardware, latency/throughput, memory and quality measurements.
- CI passes on supported Python and OS matrices; cancelled or runner-interrupted jobs are not considered passes.

## Specialist catalog semantics

A catalog of 100 specialist profiles means 100 bounded routing/permission definitions. It does not mean 100 independently trained models or 100 permanently running agents. Each specialist needs an approved manifest, explicit capabilities, sandboxed tools, budget, owner/data scope, audit identity and acceptance tests. Parallel execution is used only where dependencies and side effects permit it.

## Current implementation dependencies

- Specialist handoff needs signed device/workload identity adapters, recipient handler execution, terminal receipts, lease expiry/reconciliation and Windows/OCI integration tests.
- Knowledge Core needs strict production composition and end-to-end authorization through the canonical security gateway.
- Learning needs consent-aware, idempotent task outcome integration and clean exact-head CI.
- Privacy needs provider-side revocation/deletion transports and verifiable completion evidence.
- OCI readiness needs the legacy Linux service and PostgreSQL dependency chain integrated and validated in order.

A roadmap item is complete only when implementation, tests, security review, operational evidence and supported-platform acceptance are present. A document or profile definition alone is not production completion.
