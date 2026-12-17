# Optional semantic memory retrieval

Lexical retrieval remains Yuki's default. An embedding provider may be injected
through `OwnerMemoryContextFactory(semantic_embedder_for_owner=...)`. The
provider is resolved only after the authenticated owner's explicit memory
consent evaluates to true.

## Trust boundary

- Providers must declare `local_only = True` and `network_access = False`.
- Embeddings are transient. This integration adds no vector database, disk
  cache, or cloud fallback.
- Lexical retrieval defines the bounded candidate set first. Semantic ranking
  may reorder those candidates but cannot introduce other records.
- Provider errors or invalid vectors fall back to the lexical result set.
- Memory IDs, provenance, confidence, and correction metadata are preserved.
- Similarity is a relevance signal, not factual verification or contradiction
  resolution.

## Rollout

Keep the provider unset until a local embedding model's license, resource
profile, and security properties are reviewed. Compare precision/recall and
latency against the lexical baseline before enabling it for the owner.
