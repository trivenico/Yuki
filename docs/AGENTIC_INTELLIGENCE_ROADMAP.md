# Yuki Agentic Intelligence Roadmap

**Status:** engineering roadmap; capabilities are proposals until implemented and acceptance-tested.  
**Updated:** 20 December 2026

## 1. Product objective

Yuki is intended to become a dependable, privacy-preserving personal AI assistant with strong reasoning, memory, planning, tool use, multimodal interfaces, and specialist workflows. AGI and ASI are research aspirations, not current product capabilities or claims. The engineering objective is to improve measurable task performance while keeping the system understandable, controllable, and recoverable.

A large model is not, by itself, a complete assistant. Yuki's intelligence should emerge from a coordinated system of model inference, trusted context, retrieval, planning, tools, feedback, and evaluation.

## 2. Read-only capability status

Run `python main.py intelligence status` (or the packaged CLI equivalent) to inspect the sanitized provider catalog, conservative resource profile, and repository-level intelligence foundations. The command does not initialize a provider, perform network requests, or execute tools. A listed repository component is explicitly reported as present but not end-to-end production-verified; use the dedicated CI, integration, security, and operational acceptance evidence before enabling it.

Run `python main.py intelligence benchmarks` to inspect the unscored capability dimensions and the evidence required for future evaluation. Neither command assigns an AGI/ASI score or expands autonomy.

## 2. Learning without silently retraining model weights

Everyday conversations must not silently become training data or cause uncontrolled model-weight changes.

The default improvement loop is:

1. **Remember with consent:** extract user-approved preferences and durable facts into owner-scoped memory. Keep source, timestamp, confidence, sensitivity classification, and expiry/deletion metadata.
2. **Retrieve selectively:** retrieve only records authorized for the current owner and task; rank by relevance and freshness; expose provenance where practical.
3. **Adapt behavior:** use approved preferences and task feedback in the current context. Do not mutate model weights.
4. **Learn from explicit feedback:** store corrections and ratings as owner-scoped learning signals, separately from general model-training datasets.
5. **Evaluate offline:** aggregate only explicitly consented, minimized examples into a reviewable evaluation corpus. Require privacy checks, deduplication, quality review, and documented retention.
6. **Improve models deliberately:** model fine-tuning or weight updates are separate, opt-in, versioned releases with benchmark comparisons, security review, rollback, and provenance.

Deleting an owner record must propagate to every configured store and derived index. If a downstream copy cannot be verified as deleted, report the deletion as incomplete rather than claiming success.

## 3. Intelligence architecture

The canonical control plane remains Python. It owns policy decisions, identities, task state, memory access, orchestration, provider selection, audit events, and recovery.

| Layer | Responsibility | Primary implementation |
|---|---|---|
| User experience | Desktop, web, CLI, voice, accessibility | TypeScript plus existing Python UI/service boundaries |
| Application services | Chat, identity, settings, memory, tasks, approvals | Python |
| Reasoning and planning | Model adapters, structured plans, bounded reflection, verification | Python; provider-neutral contracts |
| Specialist orchestration | Catalog, manifests, grants, task queues, leases, cancellation | Python |
| Knowledge and memory | Owner-scoped stores, provenance, retrieval, retention and erasure | Python and SQL |
| Security boundary | Narrow high-assurance parsing, policy and isolation helpers | Rust where a measurable boundary benefit exists |
| Acceleration | Tensor kernels and inference optimizations | CUDA/C++, Triton, JAX, Mojo/MAX only behind stable interfaces |
| Evaluation | Offline benchmarks, regression suites, task-quality and latency metrics | Python tooling and reproducible CI |

Native acceleration is optional. It must not become a second control plane or a mandatory install dependency. Keep a portable CPU path and use benchmarks before adding CUDA, Triton, JAX, C++, Rust, Mojo, or MAX to a production execution path.

## 4. Specialist capability model

The 100 specialist entries are governed capability profiles, not 100 independent autonomous models or processes.

Each profile must declare:
- stable identity, version, owner and purpose;
- allowed task types and input/output schemas;
- required model/provider capabilities;
- least-privilege tools and data scopes;
- timeout, token, result-size and concurrency budgets;
- approval requirements and prohibited actions;
- audit fields, cancellation and recovery behavior;
- deterministic tests and an evaluation set.

A specialist is not executable merely because it appears in the catalog. It must pass manifest validation, explicit activation, authorization, and runtime availability checks. Delegation must remain bounded and attributable to the authenticated owner and initiating task.

## 5. Safe agent execution lifecycle

The standard lifecycle is:

1. authenticate the owner and establish the task scope;
2. produce a structured plan with explicit assumptions and expected effects;
3. classify each action as read-only, reversible write, external side effect, or privileged operation;
4. obtain approval for actions that require it, bound to the exact task and proposed effect;
5. execute through a least-privilege adapter or isolated backend;
6. record sanitized evidence, outputs, provider/model identity and audit correlation;
7. verify postconditions independently where possible;
8. support cancellation, lease fencing, retries, idempotency and recovery;
9. present results and request feedback without treating model confidence as proof.

No model-generated instruction may grant itself new permissions, bypass approval, alter security policy, or deploy modified code.

## 6. Measurable intelligence milestones

| Milestone | Acceptance evidence |
|---|---|
| Reliable assistant MVP | Clean-install test; one supported provider; authenticated chat; persistent conversations; clear errors and cancellation |
| Grounded memory | Owner isolation; provenance; relevance tests; retention; verified deletion across all enabled stores |
| Reliable planning | Structured plan schema; bounded steps; explicit assumptions; task completion and rollback tests |
| Specialist execution | Manifest authorization; exact-task approval; least privilege; audit; timeout; cancellation and recovery |
| Adaptive personalization | Explicit consent; correction capture; measurable preference adherence; no hidden weight updates |
| Better reasoning | Versioned benchmark suite for multi-step tasks, tool correctness, factuality, calibration and cost |
| Multimodal assistant | Separate acceptance for speech, vision and accessibility; clear recording and retention controls |
| High-assurance execution | Independently validated isolation, threat model, penetration testing and incident response |
| Research track | Reproducible experiments with capability claims limited to benchmark evidence |

Metrics should include task success, factual error rate, citation support, tool-call correctness, approval-policy violations, memory retrieval precision/recall, deletion completeness, p50/p95 latency, cancellation latency, resource consumption, and cost per successful task. Publish baselines and regressions; do not substitute a single composite “intelligence score”.

## 7. Production gates

- No production release based solely on merged code or targeted tests.
- Full cross-platform CI must pass on the exact release commit.
- Fresh install, upgrade, backup/restore, and data-erasure drills must pass.
- Secrets must remain outside logs, prompts, source control, and untrusted tool output.
- External network actions and destructive operations require explicit scope and authorization.
- Third-party skills and model outputs are untrusted input.
- Security-critical changes require review, threat-model updates, and rollback plans.
- Telemetry is minimized, documented, opt-in where appropriate, and owner-controlled.

## 8. Current integration dependencies

This roadmap does not declare the repository production-ready. The active integration work must be reconciled before release:

- PR #1605: Knowledge protocol and guarded runtime contracts.
- PR #1606: conversation citation persistence and account-erasure lifecycle, stacked on #1605.
- PR #1578: provider health and hosted specialist integration on the hosted control-plane lineage.
- PR #1603: reconciled Knowledge Core foundation.
- PR #1585: approval-bound sandbox foundation.
- PR #1595: consent-aware learning.
- PR #1598 and #1599: broader account-erasure and memory/security lifecycle work.
- PR #1498 and #1580: shared application runtime and desktop task-runtime parity.

These are draft branches with differing ancestry. Their checks cannot be combined into a claim that one integrated release commit is green. Review ancestry, changed files, security boundaries and exact-head CI before merging. Superseded PRs should be closed only after their unique changes are confirmed present in the chosen integration lineage.

## 9. Non-goals and honest claims

Yuki does not currently possess AGI or ASI. It cannot be made to “evolve” safely by allowing arbitrary self-modification or silently training on every conversation. The near-term product is a capable personal assistant with consent-based memory, measurable adaptation, bounded specialist execution, and reproducible model improvements. Research beyond that boundary must be isolated, evaluated, and described accurately.


## 10. Implementation sequencing and language adoption

The roadmap is implemented against the canonical integration branch, not by
creating one disconnected package per proposed capability. Each workstream
must identify its current owner, canonical entry point, durable state model,
authorization boundary, failure/recovery semantics, tests, operational
metrics, and release dependency before implementation is considered complete.

The default sequence is:

1. Reconcile existing PR and issue work into one coherent runtime lineage;
   compare changed files and behavior before declaring historical work
   integrated or superseded.
2. Close correctness and security gaps in persistence, identity, consent,
   audit, erasure, task lifecycle, cancellation, and recovery.
3. Prove a usable end-to-end personal assistant path on a clean install,
   including provider configuration, chat, memory, approvals, and task results.
4. Add bounded specialist capabilities through shared contracts and the
   canonical tool gateway; do not create a parallel authorization system.
5. Improve reasoning and personalization through reproducible evaluations,
   owner-approved memory, explicit feedback, and versioned retrieval/ranking.
6. Optimize only measured hot paths, preserving a portable baseline and a
   reversible deployment path.

Language selection is an engineering decision, not a feature checklist:
- Python remains the orchestration and AI/ML integration language.
- TypeScript remains the desktop/web interaction and presentation layer.
- Rust is reserved for narrow security-sensitive components where memory
  safety or a stable native boundary provides a demonstrated advantage.
- CUDA/C++, Triton, JAX, and Mojo/MAX are optional acceleration paths only
  when repeatable benchmarks show an end-to-end benefit after transfer,
  compilation, packaging, and operational costs.
- Native code must have versioned interfaces, bounded inputs, fuzzing or
  equivalent adversarial tests, reproducible builds, and a maintained
  portable fallback.

Everyday conversation can improve Yuki's personalization without silently
training a foundation model: capture only consented and appropriately
minimized signals, attach provenance and retention, retrieve them under the
current owner's authorization, evaluate whether they improve task outcomes,
and provide correction and deletion paths. Model-weight training remains a
separate opt-in research/release process. No specialist, memory record, model
output, or generated patch may grant itself permissions or publish itself.

A capability is complete only when its acceptance evidence is attached to
the exact integrated commit. Code presence, catalog entries, green tests on
a different branch, or an unreviewed historical PR are not completion
evidence.
