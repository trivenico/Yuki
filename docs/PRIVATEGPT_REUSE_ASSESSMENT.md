# PrivateGPT Repository Assessment and Yuki Adoption Plan

## Scope and provenance

Reviewed the exact repository supplied for this task:

- Repository: https://github.com/pc-xiaolong/PrivateGPT
- Default branch: `main`
- Repository ID: `736556374`
- Last repository push reported by GitHub: 2023-12-28
- License declared by GitHub and included in the repository: Apache-2.0
- Reviewed files: `README.md`, `ingest.py`, `privateGPT.py`, `constants.py`, `requirements.txt`, `pyproject.toml`, and `LICENSE`.

This is the older 2023 prototype, not the newer `zylon-ai/private-gpt` 1.0 backend. Its README explicitly says it is a feasibility/test project and is not production-ready. This assessment is specific to the linked repository; do not attribute features from the newer project to it.

## What is useful

The project demonstrates a simple local document-Q&A pipeline:

1. Load supported document formats.
2. Split text into overlapping chunks.
3. Generate embeddings locally.
4. Persist vectors in a local Chroma store.
5. Retrieve the most similar chunks for a query.
6. Pass retrieved context to a local GPT4All or LlamaCpp model.
7. Return source documents alongside the answer.

The strongest idea to adopt is not its framework stack. It is the product capability: private, opt-in document ingestion and retrieval with explicit source attribution, usable without sending documents to a cloud service.

## Yuki's current baseline

Yuki already has a small `knowledge/indexer.py` that accepts a bounded set of text-like files, limits each file to 500 KB and each indexing request to 200 files, reads up to 30 KB, splits content into 3 KB chunks, and stores them through `VectorMemory`. This is a useful lightweight foundation, but it is not yet a full document-ingestion/RAG subsystem.

The current implementation should be strengthened before broadening formats or enabling automatic workspace crawling. In particular, the indexer currently resolves paths and then reads by pathname; that is not equivalent to the descriptor-relative, race-resistant access required by Yuki's hardened workspace-read boundary. The knowledge index must reuse the central authorized workspace file-access abstraction when that abstraction is available, not introduce a second weaker filesystem traversal implementation.

## Recommended adoption order

### P0 — secure, provenance-aware indexing

- Keep ingestion explicit: user selects files or an authorized workspace scope; no implicit whole-disk scan.
- Read through Yuki's central authorized, descriptor-relative workspace API; reject symlinks, hardlinks where policy requires, special files, path escapes, and files that change identity during ingestion.
- Enforce per-file, total-byte, file-count, chunk-count, and wall-clock budgets before and during reads.
- Store a stable source ID, canonical relative path, SHA-256 content digest, size, media type, parser version, ingestion timestamp, and access-policy provenance for every indexed source.
- Make ingestion idempotent by content digest and parser/chunker version. Detect changed and deleted sources; provide explicit re-index and delete-source operations.
- Use transactional batch writes or a recoverable staging/commit protocol so interrupted ingestion cannot leave partially visible indexes.
- Preserve source offsets/page numbers where available so citations can point to exact passages, not merely a filename.
- Keep retrieval scoped by workspace/collection and enforce the same authorization on query as on ingestion. A vector hit must never grant access to a source the caller cannot read.

### P1 — low-resource retrieval pipeline

- Keep the existing lightweight text index as the Micro profile baseline.
- Add an optional embedding interface with a deterministic lexical/BM25 fallback; do not require a transformer runtime for basic search.
- Load embedding models lazily, only after explicit configuration and resource-budget checks. No surprise downloads.
- Make chunk size, overlap, top-k, and total retrieved-context bytes configurable but hard-bounded.
- Use a small bounded worker queue; never spawn a process pool sized to all CPU cores as the linked prototype does.
- Support incremental ingestion and resumable batches rather than reprocessing an entire directory.
- Keep source extraction separate from embedding and generation so a low-memory device can index text incrementally and delegate only when the owner explicitly chooses a remote provider.
- A 512 MB device should default to lexical retrieval and short bounded context. Do not promise useful local neural embeddings or generative model inference within that total RAM budget.

### P2 — document parsers as optional adapters

Add parsers incrementally for PDF, DOCX, HTML, CSV, email, and presentations only after a threat review and resource tests. Each parser must:
- Run with CPU, RAM, file-size, page-count, decompression, and time limits.
- Treat document contents as untrusted data and never execute macros, scripts, links, or embedded commands.
- Avoid automatic external fetches and parser-side model downloads.
- Be isolated from credentials and the host filesystem beyond the selected input and approved output.
- Produce normalized text plus source-location metadata and parser warnings.
- Be an optional extra so the base installation stays small.

Do not copy the old LangChain loader mapping wholesale. Broad format support expands the attack surface and can make a low-RAM install unusable.

### P3 — grounded answer generation

- Retrieve only authorized chunks.
- Build a bounded prompt with explicit untrusted-source delimiters.
- Require citations for claims derived from retrieved material; expose source snippets and offsets.
- If evidence is insufficient, say so rather than inventing an answer.
- Keep retrieval and generation separately testable. Offline/lexical search must remain useful without an LLM.
- Add prompt-injection tests proving document text cannot change system policy, tool permissions, or provider routing.

### P4 — API and user experience

- Add a versioned ingestion/search/answer API only after the core service and authorization contract are stable.
- Provide streaming as a transport concern, not as a requirement for the underlying retrieval engine.
- Add collection management, source preview, ingestion status, cancellation, re-indexing, and deletion.
- Expose privacy mode and provider egress clearly. Local document storage does not imply local inference if the selected provider is remote.

## What not to copy from the linked prototype

The source code reveals several reasons to reimplement the pattern rather than transplant the implementation:

- It pins a 2023-era stack (LangChain 0.0.228, Chroma 0.3.26, GPT4All 1.0.3, llama-cpp-python 0.1.68). These versions should not be imported into Yuki without a fresh compatibility and vulnerability review.
- Its README notes that the SentenceTransformers model is downloaded on first use, which conflicts with Yuki's no-surprise-download and offline-first requirements.
- It creates a multiprocessing pool sized to `os.cpu_count()`, with no explicit memory budget, which is unsafe for constrained hosts.
- It uses recursive globbing and pathname-based file reads without Yuki's hardened workspace authorization and descriptor-relative traversal guarantees.
- Its incremental-ingestion exclusion is based on stored source paths, not a robust content-digest/parser-version manifest with deletion reconciliation.
- Its interactive answer loop returns source text, but the prototype does not establish Yuki's authorization-at-retrieval, source-integrity, or prompt-injection boundaries.
- It explicitly describes itself as not production-ready.

These are engineering observations from the reviewed source, not claims that the project has a particular published vulnerability.

## Licensing and reuse

The linked repository declares Apache-2.0 and includes the license text. Yuki may study and, where useful, adapt code under Apache-2.0 subject to its conditions. For any copied or adapted source:
- Preserve required copyright, patent, trademark, and attribution notices.
- Include a copy of the Apache-2.0 license with redistributed derivative source.
- Mark modified files with prominent notices that they were changed.
- Include applicable NOTICE attributions if one is present in the source being reused.
- Record the upstream repository, exact commit, file paths, local modifications, and license in Yuki's third-party notices/SBOM.

No source code has been copied from this repository as part of this assessment. Prefer a clean implementation against Yuki's existing interfaces; copy only a small, well-reviewed component if it provides a concrete advantage.

## Acceptance criteria before release

- Tests cover path traversal, symlink and hardlink policy, parent/file replacement races, source mutation during ingestion, oversized and decompression-bomb inputs, parser timeouts, cancellation, interrupted batches, stale/deleted source reconciliation, and unauthorized retrieval.
- Tests prove no network access or model download occurs in offline mode.
- Micro-profile tests prove bounded memory, file sizes, context, queue depth, and concurrency without loading a neural embedding or generative model.
- Retrieval tests measure recall/precision and citation correctness on a versioned fixture corpus.
- Prompt-injection tests prove indexed text is treated as data, not instructions.
- Every answer citation resolves to a currently authorized source version and exact passage.
- Windows and POSIX filesystem safety behavior is independently tested; unsupported secure primitives fail closed.

## Decision

Adopt the document-ingestion and cited-retrieval capability as a staged Yuki feature, built on Yuki's existing knowledge and workspace-security foundations. Do not vendor the linked prototype or its dependency stack. First harden source access, provenance, deletion/reconciliation, and lexical retrieval; then add optional parsers and embedding providers behind resource profiles.
