# Knowledge Core: SQLite Schema and Transaction Blueprint

**Status:** Implementation blueprint; not a runtime migration or feature enablement
**Parent contract:** [Source-scoped storage and retrieval contract](KNOWLEDGE_CORE_SOURCE_SCOPED_STORAGE_CONTRACT.md)
**Storage target:** SQLite, foreign keys enabled on every connection, WAL where supported by the private-store policy

This document turns the source-scoped contract into a concrete relational layout and transaction sequence. It deliberately does not connect the current `KnowledgeIndexer`, `VectorMemory`, or conversational `MemoryStore` to this schema.

## 1. Database invariants

- The repository generates every scope, source, generation, and chunk identifier.
- A source belongs to one immutable scope. A generation and every chunk carry the same scope and source keys, enforced with composite foreign keys.
- `active_generation_id` on a source is the sole retrieval activation pointer. Retrieval must join through that pointer and require an active scope and source.
- Staging generations are never searchable. A generation becomes visible only through one committed pointer switch.
- Deletion first clears the activation pointer and changes source/scope status in a transaction. Physical text reclamation is later and idempotent.
- SQL parameters are always bound; identifiers and sort expressions are never interpolated from user input.
- Foreign-key enforcement is verified at connection startup with `PRAGMA foreign_keys`; startup fails if it is off.

## 2. SQLite DDL reference

The following is a schema blueprint. The migration must be versioned, tested against the repository's SQLite minimum version, and applied only after the private database path/ACL checks pass.

```sql
PRAGMA foreign_keys = ON;

CREATE TABLE knowledge_scopes (
    scope_id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    workspace_id TEXT NOT NULL,
    policy_version TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('active', 'revoked', 'deleting', 'deleted')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (scope_id, owner_id, workspace_id)
);

CREATE INDEX idx_knowledge_scopes_owner_workspace
    ON knowledge_scopes(owner_id, workspace_id, status);

CREATE TABLE knowledge_sources (
    source_id TEXT PRIMARY KEY,
    scope_id TEXT NOT NULL REFERENCES knowledge_scopes(scope_id),
    relative_path TEXT NOT NULL,
    file_identity TEXT NOT NULL,
    content_sha256 TEXT NOT NULL CHECK (length(content_sha256) = 64),
    parser_id TEXT NOT NULL,
    parser_version TEXT NOT NULL,
    chunker_id TEXT NOT NULL,
    chunker_version TEXT NOT NULL,
    active_generation_id TEXT,
    status TEXT NOT NULL CHECK (
        status IN ('pending', 'active', 'stale', 'deleting', 'deleted', 'failed')
    ),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (scope_id, relative_path, source_id),
    UNIQUE (source_id, scope_id),
    FOREIGN KEY (source_id, active_generation_id, scope_id)
        REFERENCES knowledge_generations(source_id, generation_id, scope_id)
        DEFERRABLE INITIALLY DEFERRED,
    CHECK (
        (status = 'active' AND active_generation_id IS NOT NULL)
        OR (status <> 'active' AND active_generation_id IS NULL)
    )
);

CREATE INDEX idx_knowledge_sources_scope_status
    ON knowledge_sources(scope_id, status);

CREATE TABLE knowledge_generations (
    generation_id TEXT PRIMARY KEY,
    source_id TEXT NOT NULL,
    scope_id TEXT NOT NULL,
    content_sha256 TEXT NOT NULL CHECK (length(content_sha256) = 64),
    manifest_sha256 TEXT NOT NULL CHECK (length(manifest_sha256) = 64),
    parser_id TEXT NOT NULL,
    parser_version TEXT NOT NULL,
    chunker_id TEXT NOT NULL,
    chunker_version TEXT NOT NULL,
    state TEXT NOT NULL CHECK (
        state IN ('staging', 'active', 'retired', 'aborted')
    ),
    chunk_count INTEGER NOT NULL CHECK (chunk_count >= 0),
    created_at TEXT NOT NULL,
    activated_at TEXT,
    FOREIGN KEY (source_id, scope_id)
        REFERENCES knowledge_sources(source_id, scope_id) ON DELETE CASCADE,
    UNIQUE (source_id, generation_id, scope_id)
);

CREATE INDEX idx_knowledge_generations_source_state
    ON knowledge_generations(source_id, state);

CREATE TABLE knowledge_chunks (
    chunk_id TEXT PRIMARY KEY,
    generation_id TEXT NOT NULL,
    source_id TEXT NOT NULL,
    scope_id TEXT NOT NULL,
    ordinal INTEGER NOT NULL CHECK (ordinal >= 0),
    text TEXT NOT NULL,
    text_sha256 TEXT NOT NULL CHECK (length(text_sha256) = 64),
    byte_start INTEGER NOT NULL CHECK (byte_start >= 0),
    byte_end INTEGER NOT NULL CHECK (byte_end >= byte_start),
    token_count INTEGER NOT NULL CHECK (token_count >= 0),
    UNIQUE (generation_id, ordinal),
    UNIQUE (chunk_id, generation_id, source_id, scope_id),
    FOREIGN KEY (source_id, generation_id, scope_id)
        REFERENCES knowledge_generations(source_id, generation_id, scope_id)
        ON DELETE CASCADE
);

CREATE INDEX idx_knowledge_chunks_generation_order
    ON knowledge_chunks(generation_id, ordinal);

-- Optional lexical posting table. It contains no independent authority:
-- every candidate must join back to active source/generation/chunk rows.
CREATE TABLE knowledge_terms (
    term TEXT NOT NULL,
    chunk_id TEXT NOT NULL,
    generation_id TEXT NOT NULL,
    source_id TEXT NOT NULL,
    scope_id TEXT NOT NULL,
    term_frequency INTEGER NOT NULL CHECK (term_frequency > 0),
    PRIMARY KEY (term, chunk_id),
    FOREIGN KEY (chunk_id, generation_id, source_id, scope_id)
        REFERENCES knowledge_chunks(chunk_id, generation_id, source_id, scope_id)
        ON DELETE CASCADE
);

CREATE INDEX idx_knowledge_terms_term_scope
    ON knowledge_terms(term, scope_id, generation_id);

CREATE TABLE knowledge_tombstones (
    tombstone_id TEXT PRIMARY KEY,
    scope_id TEXT NOT NULL,
    source_id TEXT NOT NULL,
    content_sha256 TEXT,
    reason TEXT NOT NULL,
    deleted_at TEXT NOT NULL,
    FOREIGN KEY (scope_id) REFERENCES knowledge_scopes(scope_id)
);

CREATE INDEX idx_knowledge_tombstones_source
    ON knowledge_tombstones(scope_id, source_id, deleted_at);
```

**Migration note:** SQLite permits a foreign key to reference a table created later in the migration, but the migration must create all referenced tables before inserting rows and must run a foreign-key check before commit. If the supported SQLite version or migration runner cannot safely handle the deferred circular source/generation reference, use a two-phase schema migration: create scopes, sources without the active-generation FK, generations/chunks, then add the pointer constraint through a table rebuild. Do not silently omit the invariant.

## 3. Canonical retrieval query shape

The authorization service first resolves the authenticated principal's currently permitted workspace scopes. Those scope IDs are internal outputs from that trusted service, not caller-provided filters. For each lexical candidate, materialize text only by joining the active pointer:

```sql
SELECT
    c.chunk_id, c.generation_id, c.source_id, c.scope_id,
    s.relative_path, s.content_sha256,
    g.parser_id, g.parser_version, g.chunker_id, g.chunker_version,
    c.byte_start, c.byte_end, c.text, c.text_sha256
FROM knowledge_terms AS t
JOIN knowledge_chunks AS c
  ON c.chunk_id = t.chunk_id
 AND c.generation_id = t.generation_id
 AND c.source_id = t.source_id
 AND c.scope_id = t.scope_id
JOIN knowledge_generations AS g
  ON g.source_id = c.source_id
 AND g.generation_id = c.generation_id
 AND g.scope_id = c.scope_id
JOIN knowledge_sources AS s
  ON s.source_id = c.source_id
 AND s.scope_id = c.scope_id
JOIN knowledge_scopes AS w
  ON w.scope_id = s.scope_id
WHERE t.term = ?
  AND s.active_generation_id = g.generation_id
  AND s.status = 'active'
  AND g.state = 'active'
  AND w.status = 'active'
  AND s.scope_id IN (?, ...);
```

The placeholder list is generated only from a bounded, non-empty trusted authorization result and each value is bound as a parameter. If authorization returns no scopes or is unavailable, return no document text. The application must revalidate authorization for each candidate before returning its excerpt; a scope filter is defense in depth, not a substitute for reauthorization.

A lexical candidate index (including FTS) is never itself an access-control boundary. Candidate IDs must always be joined to the authoritative rows above before chunk text is selected.

## 4. Candidate generation transaction

Parsing and chunk preparation happen outside the write transaction, under explicit byte, CPU, memory, time, and chunk-count budgets. The secure reader supplies the exact bytes, file identity, and digest. No path-based reread is permitted.

1. Authenticate and authorize source read; obtain the opaque grant.
2. Read bytes through the central secure reader and compute the digest from those exact bytes.
3. Parse and chunk deterministically; compute every chunk digest and the canonical ordered manifest digest.
4. Revalidate the grant and source identity/digest before staging.
5. Begin a short `BEGIN IMMEDIATE` transaction. Insert a generation with `state='staging'`, then insert all chunks and lexical terms. Verify row counts and manifest digest before commit. A staging generation is not searchable.
6. Revalidate the grant and reopen/verify the same file identity and content digest outside the write transaction. If authorization, identity, digest, or parser/chunker version changed, mark the candidate aborted and stop.
7. Begin a second `BEGIN IMMEDIATE` transaction. Read the current source row; verify its scope, expected previous active generation, current state, and candidate manifest. Update the source pointer and state atomically; retire the previous generation and mark the candidate active in the same transaction. Use a compare-and-swap predicate on the previous pointer so a slower index job cannot overwrite a newer generation.
8. Commit. Retrieval sees either the old active generation or the new one, never a mixture.

The authorization service must define how policy revision is revalidated and how revocation races are handled. A database transaction cannot make a remote authorization decision atomic. Therefore, retrieval-time authorization remains mandatory even for recently activated generations. If the authorization service cannot provide a current decision, no content is returned.

### Compare-and-swap activation shape

```sql
UPDATE knowledge_sources
SET active_generation_id = ?,
    content_sha256 = ?,
    parser_id = ?,
    parser_version = ?,
    chunker_id = ?,
    chunker_version = ?,
    status = 'active',
    updated_at = ?
WHERE source_id = ?
  AND scope_id = ?
  AND status IN ('pending', 'active', 'stale')
  AND active_generation_id IS ?;
```

Require exactly one updated row. If the row count is zero, roll back the activation transaction; the candidate is stale or the source changed concurrently. The application must not treat a successful candidate insert as successful indexing until this pointer update commits.

## 5. Deletion and cleanup

**Logical deletion (synchronous):** in one transaction, write a tombstone, set `active_generation_id=NULL`, and set source status to `deleting` (or scope status to `revoked` for workspace-wide revocation). The canonical retrieval query then returns no rows immediately after commit.

**Physical reclamation (asynchronous):** delete lexical terms and chunks for inactive generations in bounded batches, then delete generations, then mark source `deleted`. Repeating the cleanup is safe. Do not delete a generation referenced by any source's active pointer. Preserve only the tombstone metadata; never copy source text into audit records.

**Reconciliation:** only a complete, authorized inventory can mark a missing source stale/deleted. A failed, partial, timed-out, or inaccessible directory enumeration must leave the previous manifest intact and record a retryable reconciliation error.

## 6. Resource budgets for Micro profile

Initial configurable defaults (to be benchmarked and adjusted; not hard real-time guarantees):

| Limit | Initial ceiling |
|---|---:|
| Source bytes | 500 KB |
| Chunks per source | 256 |
| Chunk text | 3,000 characters |
| Terms per chunk | 2,000 |
| Search query | 1,000 characters |
| Results returned | 20 |
| Concurrent indexing workers | 1 |
| Candidate batch | 16 chunks |

Use streaming reads and bounded batches. Avoid loading the whole workspace or all chunks into memory. Embeddings remain a separate optional subsystem and are not part of this schema or the Micro profile baseline.

## 7. Required tests before implementation can be enabled

- Foreign keys reject a chunk whose source, generation, or scope do not match.
- Foreign keys reject a source pointer to another source's generation.
- Staging and aborted generations never appear in canonical retrieval.
- Activation is atomic under injected crash points before and after pointer update.
- Concurrent indexing jobs cannot replace a newer active generation with a stale candidate.
- A failed authorization revalidation or file identity/digest mismatch prevents activation.
- Scope/source revocation immediately removes all matching chunks from retrieval.
- Physical cleanup is idempotent and never deletes an active generation.
- Partial inventory never causes source deletion.
- Candidate lookup cannot bypass the active-pointer join by supplying a chunk or generation ID.
- Query, result, worker, term, chunk, and byte budgets are enforced.
- Run `PRAGMA foreign_key_check` and `PRAGMA integrity_check` in migration/recovery tests.

## 8. Explicit non-goals

This schema does not implement authorization, secure filesystem reads, a Windows handle-relative reader, encryption, a parser sandbox, embeddings, model training, or an autonomous agent. It must not be wired into the existing KnowledgeIndexer until the parent contract's reader and retrieval gates are satisfied.
