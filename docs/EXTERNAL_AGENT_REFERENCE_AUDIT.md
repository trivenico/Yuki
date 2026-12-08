# Yuki external-reference audit (living document)

This register keeps the external projects used as product/engineering references visible during Yuki's production work. The current Project memory identifies these names from prior Yuki discussions; the exact original user-pasted URLs were not recoverable from the indexed conversation/library search in this pass. Links below are canonical public references verified during this audit, not a claim that these are byte-for-byte the original URLs.

## Reference register

| Reference | Canonical source | Useful patterns to evaluate for Yuki | Adoption guardrails |
|---|---|---|---|
| Hermes Agent (possibly the earlier “Hermer” reference) | https://github.com/NousResearch/hermes-agent | Persistent memory, session recall, skill creation/improvement, terminal UX, scheduled jobs, delegated subagents, provider choice, explicit tool approval and container isolation | Do not copy a large tool surface without threat-modeling permissions, secrets, terminal isolation, and cross-session identity. |
| OpenClaw | https://github.com/openclaw/openclaw | Personal assistant across channels/devices, local ownership of state, pluggable models and agent harnesses | Channel integrations require per-channel authentication, pairing/allowlists, secret handling, and abuse limits. Yuki remains single-owner and local-first. |
| OpenJarvis | https://github.com/open-jarvis/OpenJarvis | Local-first model engine, hardware-aware model selection, agent modes, tools and memory, evaluation of latency/energy/cost, local API/UI | Treat as an architecture and evaluation reference, not as evidence that Yuki already supports those integrations. Preserve cloud opt-in and transparent provider status. |
| Stonic AI | https://stonicai.com/ | JARVIS-like desktop experience, character/voice, persistent memory, visible agent roles/status, computer agent with visible steps and stop control | Product/UX quality reference only. Do not claim parity. Computer-use actions need visible execution, interruption, least privilege, and explicit approval for consequential actions. |
| Google Jules | https://jules.google/docs/ and https://blog.google/innovation-and-ai/models-and-research/google-labs/jules-now-available/ | Asynchronous repository tasks, planning before execution, isolated VM, parallel tasks, visible diffs, tests and PR-based delivery | Yuki needs durable job state, bounded execution, workspace isolation, cancellation, audit events, and test evidence before claiming equivalent autonomous engineering. |
| Myrra (user previously referred to as “Myraa”) | https://www.myrra.ai/ | Voice-first live meeting participation, retrieval of relevant context, real-time action items | This is a meeting/enterprise voice-agent product, not necessarily the exact historical reference. Treat as optional inspiration; do not add meeting recording or external communications without explicit owner setup and consent. |

## Feature-to-Yuki audit

Status reflects the repository audit context available for this document, not a fresh end-to-end test run.

- **Local-first personal assistant:** partial. Yuki has local CLI and memory foundations, but provider defaults, integrations, and deployment boundaries must be configured and validated.
- **Persistent memory and recall:** partial/scaffolded. Local notes and learning records exist; robust semantic retrieval, retention policy, backup/restore, and sensitive-data controls need separate qualification.
- **Skill/tool ecosystem:** partial. An allow-listed tool set exists. The skill/plugin runtime is not a security sandbox; Python imports can execute with Yuki's process privileges.
- **Multi-agent delegation:** partial/scaffolded. Some coordinator/worker workflow modules and PRs exist; end-to-end orchestration, failure recovery, cancellation, and permissions need verification.
- **Computer/OS control:** not qualified for broad autonomous use. Keep destructive and external side effects behind explicit approval and constrained execution.
- **Voice/proactive presence:** partial/optional. Do not claim a reliable always-on wake-word experience without measured tests on target hardware.
- **MCP/external integrations:** partial. MCP prototypes are not proof of a fully connected runtime. Current experimental ChatGPT bridge is intentionally loopback-only.
- **Autonomous coding:** partial. Repository workflows/PRs exist, but safe workspace isolation, deterministic tests, durable jobs, and verified results are release gates.
- **Provider flexibility:** partial. Mock is the safe default; local Ollama and configured compatible adapters need runtime-level validation. Do not describe unsupported browser subscription login as integrated.
- **Production security/reliability:** incomplete. Authentication entry-point integration, audit durability, isolation, backups/recovery, and independent security review remain gates.

## Rules for future reference-driven implementation

1. Keep the user's intended product boundary: private, single-owner, JARVIS-like personal assistant; not a public SaaS.
2. For each reference feature, record: source URL, observed capability, target Yuki module, implementation status, test evidence, security impact, and explicit non-goals.
3. Do not mark a feature implemented merely because a module, command, or UI entry exists. Require an end-to-end test and honest failure state.
4. Do not bulk-import community skills or execute remote plugins without source review, permission declarations, integrity checks, and an isolated execution boundary.
5. Prefer small, reviewable PRs with exact-head CI evidence. Do not merge a security-sensitive PR on the basis of a PR description or stale workflow results.
6. Reconcile this register against the original URLs in earlier project conversations when they become available; where names are ambiguous (for example “Hermer” or “Myraa”), verify identity before making feature decisions.


## Open-source implementation shortlist — 7 December 2026

This shortlist was checked against the upstream GitHub repository metadata and top-level licensing information on 7 December 2026. A repository-level SPDX identifier is an initial filter, **not** permission to copy every directory, example, model, dataset, or dependency. Recheck the exact pinned revision and each copied path before integration.

| Project | Upstream repository | Upstream license signal | What Yuki should learn or selectively reuse | Current decision |
|---|---|---|---|---|
| LangGraph | https://github.com/langchain-ai/langgraph | MIT | Explicit state graphs, checkpoint boundaries, interrupt/resume and human approval patterns for long-running workflows | **Study patterns; do not replace Yuki's durable workflow engine.** Compare recovery semantics and tests before considering a narrow adapter. |
| Pydantic AI | https://github.com/pydantic/pydantic-ai | MIT | Typed agent dependencies, validated structured outputs, tool contracts, model/provider abstraction and evaluation ergonomics | **Highest-priority code-level review.** Reuse small typing/validation patterns where they fit existing contracts; avoid introducing a second agent loop. |
| CrewAI | https://github.com/crewAIInc/crewAI | MIT | Role/task decomposition, sequential and hierarchical team composition, delegation boundaries and event-driven flows | **Product/coordination reference.** Map useful role/flow ideas onto Yuki's specialist catalog and existing coordinator; do not create duplicate task ownership. |
| Agno | https://github.com/agno-agi/agno | Apache-2.0 | Agent service composition, session/state boundaries, tool registration and deployment packaging | **Architecture review only.** Consider only isolated adapters after checking dependency weight and runtime overlap. |
| Letta | https://github.com/letta-ai/letta | Apache-2.0 | Stateful agent memory, explicit memory blocks, archival recall and memory lifecycle design | **Memory research priority.** Compare retention, owner control, deletion/export and privacy semantics before adopting any storage design. |
| Haystack | https://github.com/deepset-ai/haystack | Apache-2.0 | Explicit retrieval pipelines, component contracts, document ingestion and retrieval evaluation | **Candidate for optional knowledge/RAG adapter** only if a measured Yuki retrieval benchmark shows a meaningful gap. |
| smolagents | https://github.com/huggingface/smolagents | Apache-2.0 | Minimal agent/tool loop, model-agnostic interfaces and inspectable action steps | **Study, but do not enable arbitrary code execution.** Any execution remains behind Yuki's separate sandbox and approval policy. |
| Langfuse | https://github.com/langfuse/langfuse | MIT for repository content outside explicitly excluded EE directories; third-party components retain their own licenses | Trace structure, spans, prompt/model version attribution, evaluation datasets and production feedback loops | **Observability integration candidate.** Evaluate self-hosting cost and data minimization; never copy `ee/` or other excluded paths under the MIT grant. |

The broader 2026 framework landscape also includes Microsoft Agent Framework, Google ADK, Strands, Mastra and LlamaIndex Workflows; choose by Yuki's Python-first architecture, provider independence, deployment needs and license review rather than popularity alone. A comparative landscape is useful for discovery, but upstream repositories and pinned source files remain the authority for adoption decisions.

### Yuki-specific reuse priorities

1. **Evaluation and regression harness (first).** Study Pydantic AI and Langfuse evaluation patterns, then extend Yuki's existing `evaluation/` contracts with versioned task cases, structured assertions, failure taxonomies, latency/token/cost measurements and reproducible reports. Do not add a telemetry service until local redaction and retention requirements are explicit.
2. **Typed specialist contracts (second).** Review Pydantic AI's schema/dependency patterns and apply only the small concepts that strengthen Yuki's existing manifest, tool and result contracts. Preserve Yuki's authoritative permission checks and owner approval.
3. **Workflow conformance (third).** Compare Yuki's durable workflow, leases, cancellation and recovery against LangGraph checkpoint/interrupt behavior. Add differential conformance tests around crash/resume, cancellation, replay and human approval; do not maintain two competing task stores.
4. **Memory evaluation (fourth).** Compare Letta's memory lifecycle and Haystack retrieval components against Yuki's current memory/retrieval implementation using a fixed, privacy-safe corpus. Measure recall quality, source attribution, deletion, backup/restore, latency and resource use before choosing an adapter.
5. **Specialist team patterns (fifth).** Use CrewAI/Agno examples to improve role descriptions, delegation and visible progress, but keep the 100-role catalog as capability metadata. A specialist is operational only when its implementation, scoped tools, budgets, health, tests and end-to-end workflow are present.

### Copying and dependency intake policy

For every proposed upstream code reuse, create a small intake record containing: upstream URL, immutable commit/tag, exact source paths, per-path license, copyright notices, required NOTICE/attribution files, transitive dependency licenses, security advisories, local modifications, destination paths, and tests. Keep original license headers and required notices. Add the license text and attribution to Yuki's third-party notices when required. Never infer a license from a README badge, a Hugging Face tag, or a repository-level license field when the file is in an excluded directory.

Do not copy code from a source with no clear license, or from GPL/AGPL/SSPL/BSL or other reciprocal/restricted terms, without a separate compatibility decision. Do not import model weights, datasets, prompts, generated assets or skills under the source-code license assumption; each artifact has its own terms. Pin dependencies, review install/build scripts, scan the exact revision, and test in isolation before allowing runtime access.

**No upstream source code has been copied by this audit.** This is an evidence-backed selection and design review, not an assertion that any of these projects are already integrated. The next implementation should be the smallest high-value conformance/evaluation improvement, not a wholesale framework migration.


## Retrieval benchmark implementation update

The first retrieval evaluation slice is now implemented in `evaluation/retrieval_benchmark.py` with tests in `tests/test_retrieval_benchmark.py`, and the Phase 91 GitHub Actions matrix runs that test suite. It evaluates an injected search adapter against owner-supplied relevant-document judgments and reports macro Recall@k, Precision@k, MRR, nDCG@k and hit rate.

The report stores query SHA-256 digests and aggregate/per-case metrics, not query text or document IDs. Inputs, result counts, IDs, case count and top-k are bounded; duplicate IDs and malformed adapter output fail closed. The benchmark is deterministic for a fixed timestamp and input ordering is normalized before digesting. Provenance remains explicitly unverified: this is a scoring harness, not proof that judgments are correct, not an embedding implementation, and not a model/retriever promotion mechanism.

Next, run the same fixed, privacy-safe corpus against Yuki's current lexical `VectorMemory.search` adapter and one candidate embedding/retrieval adapter. Compare retrieval quality, latency, resource use, deletion behavior and data residency before adding any runtime dependency. No third-party retrieval implementation has been copied into Yuki in this slice.
