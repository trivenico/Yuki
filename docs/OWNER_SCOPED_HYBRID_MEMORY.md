# Owner-scoped hybrid memory retrieval

Yuki's existing owner-memory system remains the canonical memory store. It
stores each owner's memory in a private namespace. The production web launcher
uses the encrypted AES-GCM backend with a key held in the operating-system
keyring; tests and explicit local configurations may inject another backend. This retrieval
extension does not introduce a second plaintext SQLite memory database.

## Retrieval modes

- The default remains bounded lexical retrieval over at most 200 entries.
- An application may inject an `embedding_provider(text)` into
  `OwnerMemoryService`. The provider returns a finite numeric vector.
- Results combine lexical overlap and cosine similarity. The default lexical
  weight is 0.35; set it to 0 for semantic-only ranking or 1 for lexical-only
  ranking by constructing `MemoryContextAdapter` directly.
- Embeddings are computed transiently at retrieval time and are not persisted.
  The embedding dimension is bounded to 8192.

## Security and consent

- The owner-specific encrypted store remains the source of truth.
- The provider is invoked only after the owner memory consent check and only
  over entries loaded from that owner's store.
- Consent is rechecked after retrieval; the owner lifecycle lock serializes
  context retrieval with erase and consent changes.
- The provider must be local or explicitly approved for the owner's data.
  Do not inject a remote provider without a separate data-processing and
  consent review. Provider calls run synchronously inside the lifecycle lock,
  so providers must be bounded and must not perform unbounded network I/O.
- Invalid vectors, dimension mismatches and provider failures fail closed;
  partial semantic results are never returned.
- Memory remains untrusted reference context, not executable instructions.
- This feature updates retrieval, not foundation-model weights. Conversations
  can improve the assistant's usable context only through consented memory.

## Validation

Run:

```bash
python -m unittest tests.test_owner_memory_service
```

The application launcher does not configure an embedding provider by default.
Until a local/approved provider is supplied, Yuki uses its existing lexical
retrieval path. This avoids silently sending private memory to an external
embedding service.


## Advisory memory intelligence

The authenticated memory API exposes `GET /v1/memory/insights`. It analyzes
at most the latest 50 entries belonging to the authenticated owner and returns
exact-duplicate, high-overlap duplicate, and heuristic contradiction candidates.
The operation is read-only, serialized with the owner's lifecycle lock, hidden
when memory consent is disabled, and returns memory identifiers rather than
memory text. Every finding requires human review. Similarity and contradiction
heuristics are not authoritative and must never trigger automatic deletion,
merging, or memory promotion.
