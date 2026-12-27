# Yuki Agentic Intelligence Roadmap

**Status:** engineering roadmap; capabilities are proposals until implemented and acceptance-tested.  
**Updated:** 27 December 2026

## 1. Product objective

Yuki's product target is to deliver progressively stronger general-purpose assistant capabilities: reasoning, memory, planning, tool use, multimodal interaction, specialist collaboration, learning and adaptive problem solving. These are intended runtime capabilities, not merely a research track. AGI and ASI remain capability horizons rather than claims about what Yuki has already achieved; every shipped behavior must be described and validated through measurable acceptance evidence. The engineering objective is to improve task performance while keeping the system understandable, controllable, private and recoverable.

A large model is not, by itself, a complete assistant. Yuki's intelligence should emerge from a coordinated system of model inference, trusted context, retrieval, planning, tools, feedback, and evaluation.

## 2. Read-only capability status

Run `python main.py intelligence status` to inspect sanitized local provider metadata, runtime information, and repository-level intelligence foundations. The command does not initialize a provider, perform network requests, or execute tools. Component presence is not end-to-end production acceptance.

Run `python main.py intelligence benchmarks` to inspect the unscored capability dimensions and evidence requirements. Neither command assigns an AGI/ASI score or expands autonomy.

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

- PR #1605: closed unmerged; Knowledge protocol and guarded runtime contracts require a current-main review before selective recovery.
- PR #1606: open; conversation citation persistence and account-erasure lifecycle, stacked on #1605.
- PR #1578: open; provider health and hosted specialist integration on the hosted control-plane lineage.
- PR #1603: open; reconciled Knowledge Core foundation.
- PR #1585: open; approval-bound sandbox foundation.
- PR #1595: open; consent, experience and owner-learning service slices have been selectively recovered to main. The local task runtime and explicit CLI consent/reconciliation path are now integrated; authenticated desktop/web API composition, feedback UI, broader retention workflows and cross-platform acceptance remain outstanding.
- PR #1598 and #1599: open; broader account-erasure and memory/security lifecycle work.
- PR #1498 and #1580: open; shared application runtime and desktop task-runtime parity.

These are draft branches with differing ancestry. Their checks cannot be combined into a claim that one integrated release commit is green. Review ancestry, changed files, security boundaries and exact-head CI before merging. Superseded PRs should be closed only after their unique changes are confirmed present in the chosen integration lineage.

## 9. Non-goals and honest claims

Yuki does not currently possess AGI or ASI. It cannot be made to “evolve” safely by allowing arbitrary self-modification or silently training on every conversation. The near-term product is a capable personal assistant with consent-based memory, measurable adaptation, bounded specialist execution, and reproducible model improvements. Research beyond that boundary must be isolated, evaluated, and described accurately.


## Main-branch recovery note — 21 December 2026

The owner-scoped learning service, consent and experience ledgers, preference ledger, and deterministic insight analysis have been selectively recovered into `main`. Local task-runtime composition and explicit CLI consent controls are now present. Authenticated desktop/web API composition, feedback UI, broader retention workflows and cross-platform acceptance remain incomplete. See `docs/OWNER_SCOPED_LEARNING.md` and `docs/LEGACY_PR_INTEGRATION_BACKLOG.md` for current boundaries.


## Durable task-feedback reconciliation — 21 December 2026

The canonical `TaskRuntime` now exposes an explicitly authorized `reconcile_learning_events(actor_id=..., limit=...)` maintenance operation. It scans a bounded global event page, resolves each task's owner through the host-supplied trusted `learning_owner_resolver`, and records only completed or failed task outcomes for the authenticated owner. It does not copy task result or conversation content into the learning ledger.

The SQLite workflow store keeps a separate cursor per owner using a domain-separated SHA-256 owner digest. Cursor advancement uses compare-and-swap and happens only after the entire page has been handled. The learning ledger's source-event idempotency makes replay safe if the process fails before cursor commit. Consent is checked again by `OwnerLearningService` at write time; a revoked or disabled owner signal is skipped rather than promoted.

This is an on-demand maintenance API, not a background scheduler. The local CLI exposes `python main.py learning reconcile --limit 100`; it initializes no provider and processes at most 100 events per invocation. Local consent is managed with `python main.py learning consent status|enable|disable`; enable/disable require confirmation. Consent records now carry a monotonically increasing generation. Each terminal task event captures the current generation and whether learning was eligible at completion, and replay requires the same still-enabled generation. Revocation/re-enablement therefore cannot backfill signals from a prior consent period. A trusted host must explicitly authorize `task:learning:reconcile` for the owner and invoke it under a bounded supervisor. No owner enumeration, model-weight updates, or autonomous scheduling is introduced. Tests and exact-head CI must pass before treating this integration as accepted.


Local owner consent can be inspected and changed through `python main.py learning consent status`, `python main.py learning consent enable`, and `python main.py learning consent disable`. Enabling and disabling require interactive confirmation. Local learning defaults off; model-training consent remains off and no model-weight updates are performed. Disabling local learning erases the local learning ledger through the owner service.


Consent schema version 2 adds an owner consent-generation counter. Existing version 1 records migrate in memory with generation zero and are rewritten on the next explicit consent update. Revocation retains only a one-way owner-keyed generation tombstone so stale task events cannot become eligible after consent is re-enabled; learning signal ledgers are still erased when local consent is disabled.


## Provider dispatch security correction — 21 December 2026

The canonical `main` hybrid provider now fails closed for every cloud-allow-listed task. A task name or `YUKI_CLOUD_TASKS` entry is routing configuration, not owner approval. This change covers hybrid task routing; it does not disable an operator-selected primary cloud provider such as the default `provider: openai` configuration path. The integrated terminal checks this capability before prompting, and the provider rejects the call before invoking the cloud adapter. This deliberately disables legacy cloud inference until a trusted host injects a one-shot grant bound to the authenticated owner, unique execution ID, exact prompt digest, classification, provider destination, policy revision and expiry. Re-enablement also requires replay, retry, streaming, provider-switch, cancellation and audit-failure tests. See `docs/CLOUD_PROVIDER_ROUTING_GUARDRAIL.md`.


## Cloud-consent integration gate — 21 December 2026

The open cloud-consent work remains unmerged and must be treated as a coordinated security boundary, not as three independently shippable PRs:

- PR #1594 contains the earlier hybrid routing policy and explicitly leaves trusted grant lifecycle/composition incomplete.
- PR #1610 adds durable one-shot owner/task/classification/prompt/destination-bound grant storage and policy enforcement. Its current review still identifies a mismatch between caller-supplied task labels and persisted execution IDs, and the absence of an invocation-scoped authenticated human Principal in the actual generation envelope.
- PR #1611 propagates construction-time gateway/Principal dependencies through provider composition, but the current execution composition still constructs a plain `ProviderAgentAdapter`; it does not prove that the one-shot grant reaches each real streaming and non-streaming provider invocation. A process-wide Principal is not a substitute for per-invocation owner identity.
- Direct primary cloud-provider selection (for example `provider: openai`) must be covered by the same authorization boundary. Hybrid-only enforcement does not prove that all cloud egress is gated.

**Release rule:** keep cloud export disabled wherever the trusted request-bound grant cannot be verified. Do not merge these drafts until the real conversation/agent execution path binds authenticated owner, unique persisted execution ID, classification, exact prompt digest, exact provider/model/endpoint destination, policy revision and expiry; consumes the grant once; and preserves that scope through streaming, retries, provider switching and cancellation. Audit failure must prevent dispatch. Add adversarial end-to-end tests for cross-owner/task use, prompt/destination changes, replay, retry, cancellation, streaming and audit failure. Interactive confirmation or an allowlist is not sufficient authorization.

The exact `main` code commit reviewed for the preceding CI run was `27ba7d7136bb07386d6bf1e262e62f204efad22d`. The focused dependency-manifest, workflow-engine safety, execution-evidence, specialist-worker and specialist read-tool checks reported success. The full quality-gates matrix did not complete: its Python 3.12 Ubuntu full-suite job received a GitHub runner shutdown signal and was cancelled during `test_json_file_store.py`; Python 3.10 Ubuntu and Python 3.11 Ubuntu/Windows full-suite jobs were still running at the last job inspection. The Linux desktop bundle was cancelled and the Windows bundle was still running. This is an infrastructure cancellation plus incomplete matrix, not a passing full suite and not evidence that all tests are green. The subsequent documentation-only commit `688fb0710d987ccc4eb0c401ecd10877558815c9` had no push-triggered workflow runs at inspection. Re-run the full matrix on the latest `main` SHA before release.


## Mainline capability reconciliation — 27 December 2026

This is a capability program implemented through measurable product behavior, not a claim that Yuki has achieved AGI or ASI. The roadmap's target is to make advanced intelligence capabilities available in the running assistant, with evidence and explicit safety boundaries for each capability.

### Confirmed foundations on canonical main

- `main.py` remains the lightweight lazy dispatcher for terminal, desktop, web/API and CLI surfaces; domain implementations stay in their packages.
- The specialist catalog contains 100 governed capability profiles. A catalog entry is not an independently running agent; activation, authorization, runtime availability and task-scoped delegation remain required.
- Owner-scoped learning foundations include consent epochs, preference and experience stores, bounded improvement proposals, task-outcome attribution and erasure fencing. This adapts behavior through approved context and structured signals; it does not silently retrain foundation-model weights.
- Inference jobs use reservation identity/fencing and an encrypted operation journal. Initial owner-authorized reservation admission remains blocked by the separate integration contract in `docs/INFERENCE_RESERVATION_SAGA.md`; the production API intentionally fails closed while that coordinator is absent.

### Product capability acceptance criteria

1. **Memory:** demonstrate owner isolation, provenance, relevance/freshness handling, consent revocation and verified deletion across every configured store and derived index.
2. **Learning:** demonstrate explicit consent, consent-epoch race protection, feedback attribution, measurable improvement on held-out tasks and rollback of behavior policies. Weight training remains a separate opt-in release process.
3. **Reasoning and planning:** evaluate multi-step task completion, factual calibration, tool selection, plan repair and independent postcondition verification against versioned benchmark sets.
4. **Decision quality:** measure success, reversibility, risk, cost, latency and escalation quality; require owner approval for privileged or externally consequential actions.
5. **Creativity and problem solving:** evaluate novelty, usefulness, constraint satisfaction and reproducibility on representative tasks rather than relying on subjective capability claims.
6. **Speed and analysis:** measure end-to-end latency, throughput, memory and resource use before introducing CUDA/C++, Triton, JAX, Rust, Mojo/MAX or other specialized implementations. Preserve portable fallbacks and stable provider interfaces.
7. **Specialist collaboration:** require explicit activation, least-privilege grants, bounded budgets, authenticated task identity, cancellation, durable audit and verified outputs. The number of profiles is not a measure of autonomous workforce capacity.
8. **Self-improvement:** allow proposal generation and sandboxed evaluation only within approved scopes. Production source changes, commits, merges and deployments require separate explicit owner approval and independent verification.

### Release discipline

A capability is marked implemented only when its runtime path, authorization contract, persistence/recovery behavior, tests, observability and supported-platform acceptance evidence are present. Documentation, profiles, mock adapters and roadmap entries alone do not satisfy this gate. AGI/ASI remain aspirations; Yuki's shipped capabilities must be described by the specific measured behaviors that pass these criteria.
