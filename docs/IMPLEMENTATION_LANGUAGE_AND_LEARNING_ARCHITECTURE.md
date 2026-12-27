# Implementation Languages and Continuous Learning Architecture

## Status and claims

Yuki is a modular AI assistant under active development. This document describes the intended engineering architecture; it is not evidence that Yuki has achieved artificial general intelligence (AGI), artificial superintelligence (ASI), autonomous self-improvement, or production readiness. Those claims require reproducible evaluations, threat modelling, operational evidence, and independent review.

The goal is to improve useful task performance over time without requiring routine fine-tuning of foundation-model weights. Yuki can adapt through explicitly governed memory, retrieval, preference learning, tool use, feedback, and evaluated workflows. This is not the same as changing a model's underlying weights.

## Runtime and composition

- `main.py` remains the small, canonical application entry point. It selects and starts supported application modes; it must not become a container for domain logic.
- Domain capabilities live in focused packages with explicit interfaces and lifecycle ownership.
- Application composition is responsible for constructing shared identity, policy, provider, persistence, and worker services once and injecting the same instances where required.
- Optional integrations must fail closed when their authorization, credentials, or policy dependencies are missing. Local operation must not require a cloud account.
- Background workers are host-managed. A worker must not silently start polling, spawn unmanaged threads, or restart uncertain side-effecting tasks.
- Cross-process boundaries use bounded, versioned, validated messages. Executable callables, database handles, credentials, and authorization authority are not serialized into launch descriptors.

## Language selection

Python is the default for application orchestration, AI/ML integration, domain services, evaluation, and developer tooling. A second language is introduced only when a measured requirement justifies the added build, packaging, security, and maintenance burden.

| Technology | Intended responsibility | Adoption gate |
|---|---|---|
| Python | Canonical application, orchestration, APIs, memory, policy, evaluation | Default implementation language |
| Rust | Memory-safe native components, parsers, high-throughput bounded services | Benchmarked bottleneck or a concrete safety boundary; stable Python interface and cross-platform tests |
| CUDA C++ | Specialized GPU kernels and low-level GPU runtime integration | Reproducible GPU workload benchmark; supported hardware and fallback path |
| Triton | Custom GPU kernels for tensor workloads | Profiling proves framework kernels are insufficient; numerical correctness and hardware matrix |
| JAX | Research and experimental numerical/ML workloads | Reproducible experiments, pinned dependencies, and a production-serving boundary |
| C++ | Existing native integrations or performance-critical systems components | Demonstrated need that cannot be met more safely with Python or Rust |
| Mojo / MAX | Experimental accelerated numerical or inference components | Treat as optional until toolchain, deployment, compatibility, and performance are independently validated |
| TypeScript | Web UI and narrowly scoped external execution adapters | Python remains authoritative for identity, tasks, approvals, memory, and audit |

Do not add a language merely to increase the language count. Every native or accelerator component needs a documented owner, API contract, supported platforms, failure mode, dependency pinning, security review, and benchmark against the simpler implementation.

## Everyday learning without routine model retraining

The supported adaptation loop is:

1. **Capture only with authority.** Conversation facts, preferences, and task outcomes are retained only under the applicable owner consent, retention, and privacy policy.
2. **Separate memory classes.** Keep explicit user preferences, episodic task history, semantic knowledge, and temporary context distinguishable. Store provenance, owner scope, timestamps, and retention metadata.
3. **Retrieve with provenance.** Context assembly should return relevant, owner-authorized records with source and confidence metadata. Retrieved text is untrusted data, never executable policy or system instructions.
4. **Learn preferences conservatively.** Explicit corrections, pairwise choices, and repeated task feedback may update owner-scoped preference records. Do not silently convert a single interaction into a permanent preference.
5. **Evaluate before adapting behavior.** Use offline regression sets and online outcome signals to measure whether a proposed preference or routing change improves quality without increasing privacy, safety, latency, or cost regressions.
6. **Apply reversible changes.** Version preference and routing policies; support rollback, owner inspection, correction, export, and erasure.
7. **Keep model training separate.** Training or fine-tuning requires separate explicit consent, documented data eligibility, provenance, evaluation, and deletion/retention controls. Everyday conversation must not imply automatic foundation-model weight updates.

## Intelligence capability roadmap

The terms AGI and ASI are research aspirations, not current product capabilities. Progress should be reported as measured capabilities rather than labels.

- **Memory:** retrieval precision/recall, provenance coverage, owner isolation, retention correctness, deletion completeness, and resistance to poisoned memories.
- **Reasoning and problem solving:** task success on held-out multi-step tasks, calibration, evidence use, recovery from errors, and reproducibility.
- **Planning:** dependency correctness, resource feasibility, deadline adherence, interruption recovery, and bounded side effects.
- **Decision quality:** constraint satisfaction, uncertainty calibration, abstention quality, and human override effectiveness.
- **Creativity:** novelty judged against a baseline, usefulness, originality constraints, and user acceptance.
- **Speed and efficiency:** end-to-end latency, throughput, memory footprint, accelerator utilization, and cost per successful task.
- **Human benefit:** accessibility, user control, reliability, privacy, and measurable reduction in task burden.

Every benchmark must identify its dataset or task protocol, version, baseline, hardware, model/provider, sample size, scoring method, and known limitations. Never present a benchmark score as proof of AGI or ASI.

## Self-improvement and release safety

Yuki may inspect its own code, identify defects, draft patches, run permitted tests, and produce a review report. It must not autonomously apply self-modifications, commit, merge, promote, or deploy them.

Each proposed change must be bound to an immutable patch digest, target revision, scope, test plan, and risk summary. Human approval is authenticated and specific to that proposal. Test execution, repository write, merge, and deployment are separate permission boundaries. Approval for one action does not authorize another. Failed or uncertain side-effecting operations are not automatically replayed.

Production release requires exact-commit CI evidence on supported platforms, dependency and supply-chain checks, security review, backup/restore and migration tests, operational monitoring, rollback procedures, and an explicit release decision. Queued, skipped, cancelled, or stale workflow runs are not passing evidence.

## Architecture decision rule

Prefer the smallest design that satisfies the measured requirement. Preserve one authoritative owner identity, task store, approval system, policy engine, and audit trail. Optional accelerators and remote adapters must not create competing sources of truth. Document decisions and revisit them when benchmarks or operational evidence change.
