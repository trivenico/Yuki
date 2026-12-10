# Open-source acceleration plan for Yuki Brain

## Principle

Reuse mature, narrow libraries behind Yuki-owned interfaces. Do not replace Yuki's identity, consent, tenant isolation, approvals, task ledger, audit, or recovery contracts with a general-purpose agent framework. An upstream package is an implementation dependency, never an authority boundary.

## Adopted in this branch: BM25S

- Upstream: https://github.com/xhluca/bm25s
- Package: `bm25s>=0.3.17,<0.4`
- License: MIT
- Optional install: `pip install -e ".[memory-bm25]"`
- Adapter: `companion/bm25_memory_retriever.py`
- Runtime composition: set `memory_enabled: true` and `memory_bm25_retrieval: true` in the private Yuki configuration; `OwnerMemoryFactory` creates one retriever per owner. The lower-level `OwnerScopedMemoryProvider` also accepts a `retriever_factory` for alternate compositions.

BM25S provides fast sparse lexical retrieval. The adapter receives only the already-filtered, consented active snapshot and returns opaque memory IDs with normalized relevance scores, never memory text. `CompanionMemory` resolves those IDs against its canonical snapshot; retriever-returned text and metadata are never trusted. If the optional package is absent or the retrieval implementation fails, the existing bounded local lexical fallback remains available. Malformed IDs remain an integrity error and fail closed.

The adapter builds an in-memory index from the bounded snapshot for each query. This is deliberately simple for Yuki's current maximum of 200 candidate memories. When semantic retrieval is also enabled, BM25S supplies normalized lexical scores to Yuki's hybrid retriever and the configured embedding provider supplies cosine similarity. The current weighted fusion is deterministic and keeps ties in canonical snapshot order. A persistent per-owner index, incremental updates, multilingual stemming, and Numba acceleration are follow-up optimizations only after the Brain benchmark suite demonstrates a need.

## Reuse candidates (not blindly installed)

| Component | Potential contribution | Decision |
|---|---|---|
| Mem0 OSS — https://github.com/mem0ai/mem0 | Memory extraction, entity linking, temporal retrieval patterns, memory evaluation ideas | Do not replace Yuki's owner-scoped encrypted store, consent fences, correction lineage, or evidence contracts. Consider a separately sandboxed/import adapter after parity tests. |
| LangGraph — https://github.com/langchain-ai/langgraph | Durable graph execution, checkpoints, human-in-the-loop patterns | Study design patterns; do not replace Yuki's existing approval-aware task runtime and execution ledger without a migration case. |
| Conductor OSS — https://github.com/conductor-oss/conductor | Durable workflow engine, retry and wait orchestration | Potential external worker/workflow backend at scale. It overlaps with existing Yuki task stores and recovery, so defer until the current runtime is fully integrated and benchmarked. |
| LiteLLM — https://github.com/BerriAI/litellm | Broad model-provider compatibility, routing and fallback adapters | Defer as a mandatory dependency: Yuki already has OpenAI-compatible, Ollama, Gemini CLI and explicit local-first hybrid adapters. Revisit if provider maintenance becomes material. |
| BM25S — https://github.com/xhluca/bm25s | Efficient local sparse lexical retrieval | Adopted as an optional retrieval implementation behind the existing retriever protocol. |
| MFlashKV — https://github.com/MiniMax-AI/MFlashKV | Accelerator-to-NVMe I/O and bounded queue design lessons | Do not integrate kernel/device I/O into general Yuki. Revisit only for an isolated GPU inference-cache deployment with compatible hardware. |

## Brain completion sequence

1. Finish provider composition, source identity, evidence provenance, temporal metadata, and prompt-boundary validation.
2. Complete memory retrieval: lexical baseline, optional BM25S, later optional dense retrieval and hybrid fusion behind the same ranked-ID interface.
3. Complete context selection and budget accounting; preserve source attribution and conflict states.
4. Finish task planning/execution integration with idempotency, approvals, cancellation, and crash recovery.
5. Integrate model adapters without allowing provider responses to become policy or authorization.
6. Add versioned Brain evaluations: retrieval recall/precision, context relevance, conflict preservation, owner isolation, latency, memory cost, and task completion.
7. Run the deferred full regression/security/CI matrix and fix all failures before claiming Brain completion.

## Security and licensing gates

- Keep all optional integrations opt-in and lazily imported.
- Pin bounded version ranges and review transitive dependencies and licenses before release.
- No optional retrieval provider may write memory, mutate consent, return authoritative content, or bypass canonical ID validation.
- No model framework may execute tools outside Yuki's guarded tool protocol.
- No new dependency becomes mandatory merely because it benchmarks well on a public dataset.
- Measure on Yuki's own anonymized, versioned evaluation corpus before selecting defaults.
