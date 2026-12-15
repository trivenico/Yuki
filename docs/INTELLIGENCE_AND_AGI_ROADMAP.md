# Yuki Intelligence, AGI Research and ASI Research Roadmap

**Status:** research and engineering roadmap; not an AGI/ASI claim.

## Executive decision

Yuki will own its identity, durable state, memory policy, planning, model selection,
evaluation, permissions, approvals, and recovery. Foundation models are replaceable
inference engines. A stronger model may improve language reasoning, but it must not
become the authority for identity, permissions, persistence, or side effects.

The product goal is a capable personal assistant that degrades gracefully across
small local models, larger local models, cloud models, specialist models, and
deterministic operation without a model.

Artificial general intelligence (AGI) and artificial superintelligence (ASI) are
research concepts, not software features that can be enabled by adding a persona,
prompt, agent count, memory database, or model router. No current implementation
in this repository establishes either capability. Yuki must report evidence and
limitations rather than self-certify.

## Research basis

The Google DeepMind / ICML 2024 *Levels of AGI* framework recommends separating
capability performance, capability generality, and autonomy. It also emphasizes
ecologically valid benchmarks and careful human-AI interaction. This is a better
engineering foundation than one aggregate intelligence score.

Reference: https://proceedings.mlr.press/v235/morris24b.html

Ollama documents local inference and an OpenAI-compatible API surface for local
and cloud models. Its compatibility is a transport/interface convenience, not
evidence that different models have equivalent context limits, tool behavior,
reasoning quality, or multimodal support.

References:
- https://github.com/ollama/ollama/blob/main/docs/api/introduction.mdx
- https://github.com/ollama/ollama/blob/main/docs/api/openai-compatibility.mdx

## Engineering principles

1. **Model independence:** Yuki's core workflows work without a configured model.
2. **Capability-based routing:** route by measured capability, context size,
   latency, resource budget, privacy class, cost ceiling, and explicit user policy.
3. **No implicit cloud fallback:** private/local-only tasks stay local or fail
   clearly. Cloud use requires explicit task-level authorization.
4. **Evidence-based claims:** distinguish provider configured, live-probed,
   inference-tested, benchmarked, and production-accepted states.
5. **Safe autonomy:** generated plans and tool calls are untrusted proposals.
   Authorization, approval, audit, and recovery remain in Yuki's trusted runtime.
6. **Continuous evaluation:** model upgrades and routing changes must pass
   versioned regression suites before promotion.
7. **Human-directed learning:** preference and outcome feedback are separately
   consented; no automatic weight updates or silent data export.

## Capability workstreams

### A. Native, model-independent intelligence

- Deterministic intent classification for stable commands.
- Bounded goal decomposition and dependency-aware plans.
- Persistent task state, idempotency, leases, cancellation, and recovery.
- Retrieval over authorized, owner-scoped knowledge.
- Evidence provenance and contradiction tracking.
- Policy-aware model routing and explicit degraded modes.

### B. Model-augmented reasoning

- Structured problem decomposition and explicit assumptions.
- Independent verification passes for high-impact outputs.
- Tool proposal validation against request-advertised schemas.
- Confidence calibration based on benchmarked outcomes, not self-reported model confidence.
- Context budgeting and summarization with source references.
- Specialist delegation only to approved, activated workers.

### C. Learning and adaptation

- Explicit preference feedback (pairwise choices and corrections).
- Task outcome ledger with success criteria and user confirmation.
- Offline evaluation datasets with provenance, consent, retention, and deletion.
- Optional supervised fine-tuning or preference optimization in a separate
  training pipeline with data review, reproducible runs, model cards, and rollback.
- No online self-modification of production weights.

### D. AGI-oriented evaluation

Evaluate separate cognitive/task domains such as language, quantitative reasoning,
coding, planning, tool use, memory, perception, and novel-task adaptation. Report:
- benchmark suite and immutable version;
- model/provider identity and exact configuration;
- task count, pass count, and failure categories;
- held-out/generalization performance;
- latency, cost, and resource use;
- safety and policy violations;
- reproducibility and confidence intervals where appropriate.

Do not convert these measures into a claim of AGI. Report performance, breadth,
and the policy ceiling for autonomy separately.

### F. User-visible capability scorecard

The requested improvements—learning ability, memory, processing speed, analysis,
decision quality, problem solving, creativity, and human benefit—must be measured
as separate outcomes rather than described as a single intelligence level.

| Capability | Evaluation signal | Release gate |
|---|---|---|
| Learning | Held-out task improvement after consented feedback; compare against a no-feedback baseline | Reproducible offline evaluation; no regression in safety or privacy |
| Memory | Retrieval precision/recall, source attribution, stale-memory rate, deletion/forget verification | Owner isolation, consent enforcement, verified deletion and restore tests |
| Processing speed | End-to-end p50/p95 latency, throughput, cancellation responsiveness, CPU/RAM/VRAM | Hardware-labelled benchmark; no quality or policy regression |
| Analysis and decisions | Accuracy on versioned tasks, calibration, abstention quality, decision reversals after new evidence | Independent verification for high-impact actions; human approval where required |
| Problem solving | Goal completion, plan validity, recovery rate, tool-call correctness, cost per completed task | Held-out multi-step tasks with bounded execution and rollback |
| Creativity and innovation | Blind human ratings for novelty, usefulness, feasibility, and originality | Human review; clearly separate generated suggestions from verified facts |
| Human benefit | User-confirmed time saved, task completion, accessibility, error reduction, user satisfaction | Opt-in measurement, privacy-preserving aggregation, monitor adverse outcomes |

Every benchmark report must include the tested model/runtime version, dataset
provenance, task distribution, baseline, sample size, confidence intervals where
appropriate, hardware, latency/cost, failures, and safety outcomes. Scores must
not be combined into a self-awarded AGI/ASI label. A benchmark improvement is not
permission to expand autonomy.

### E. ASI research track

ASI research is exploratory and should remain isolated from production authority.
Candidate research areas include scalable oversight, robust evaluation under
distribution shift, interpretability, uncertainty estimation, adversarial
robustness, safe delegation, and corrigibility. There is no validated engineering
recipe for producing ASI, and no benchmark currently lets Yuki claim it.

Research prototypes must run in isolated environments with synthetic or
consented data, strict resource budgets, immutable experiment records, and
human review. They must never gain broader production permissions by virtue of
their research status or benchmark score.

## Local and cloud execution strategy

- **No model:** native commands, planning proposals, local task inspection,
  approvals, deterministic workflows, and authorized local retrieval.
- **Small local model:** classification, extraction, short summaries, simple
  drafting, and constrained task decomposition after quality testing.
- **Larger local model:** complex coding/reasoning where hardware and measured
  quality justify it.
- **Cloud model:** only for explicitly allowed tasks and data classifications.
- **Specialist model:** vision, speech, embeddings, reranking, or other narrow
  modalities through separately tested adapters.

The current provider factory already supports offline, Ollama, OpenAI-compatible,
Gemini CLI, llama.cpp, Unsloth-compatible local endpoints, and explicit Hybrid
routing. Existing Hybrid behavior is local-first and only routes named task
classes to cloud. This roadmap extends those contracts; it does not replace them
with a second router.

## Delivery order

1. Finish the active integration lineage and exact-head CI.
2. Complete provider capability metadata, live health, bounded timeouts,
   cancellation, and privacy-aware route decisions.
3. Connect the authenticated Knowledge Core host dependencies before exposing
   retrieval to model context.
4. Complete specialist activation, task execution, result validation, and
   lifecycle parity across CLI, desktop, and web.
5. Connect consented feedback to durable task outcomes and versioned evaluation.
6. Add benchmark suites and model promotion gates.
7. Run local/cloud interoperability and degraded-mode acceptance on supported OSes.
8. Keep ASI research prototypes separate from production runtime.

## Current command

python main.py intelligence status

This is a read-only inventory. It does not make provider requests, execute tools,
enable cloud routing, or classify Yuki as AGI/ASI.
