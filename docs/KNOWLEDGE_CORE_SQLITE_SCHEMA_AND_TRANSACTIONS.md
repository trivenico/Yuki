# Knowledge Core SQLite Schema and Transaction Protocol

**Status:** Proposed implementation specification; not wired into runtime  
**Parent contract:** `KNOWLEDGE_CORE_SOURCE_SCOPED_STORAGE_CONTRACT.md`  
**Scope:** Local SQLite metadata, immutable generations, bounded lexical retrieval primitives  
**Non-goals:** Filesystem authorization, secure file opening, identity grants, model embeddings, FTS ranking policy, or enabling KnowledgeIndexer

This document turns the source-scoped Knowledge Core contract into a concrete relational shape. It is intentionally a specification: the current application must not treat this schema as permission to index files or expose retrieval.

## 1. Repository boundary

Implement a dedicated `KnowledgeRepository` with its own database path and connection lifecycle. Do not store document chunks in `MemoryStore`, `VectorMemory`, or conversation tables.

The repository accepts already-authorized, bounded ingestion records from the central workspace reader. It does not accept raw filesystem paths, mint grants, authenticate principals, or decide which scope a caller may query.

Use one SQLite connection per operation, `PRAGMA foreign_keys=ON` on every connection, a bounded busy timeout, parameterized statements, and explicit transactions. Use `BEGIN IMMEDIATE` for generation promotion/deletion and other write coordination. WAL may be enabled only after validating the deployment's private-file/ACL policy for the database, WAL, and SHM files on each supported OS.

## 2. Schema version 1

The following DDL is the proposed baseline. IDs are opaque random UUID strings generated inside the repository. Timestamps are UTC ISO-8601 strings. Digests are lowercase 64-character SHA-256 hex strings. The application must validate these formats at the boundary as well as relying on database constraints.

```sql
PRAGMA foreign_keys = ON;

CREATE TABLE knowledge_schema_migrations (
    version INTEGER PRIMARY KEY CHECK (version > 0),
    applied_at TEXT NOT NULL
);

CREATE TABLE knowledge_scopes (
    scope_id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL CHECK (length(owner_id) BETWEEN 1 AND 200),
    workspace_id TEXT NOT NULL CHECK (length(workspace_id) BETWEEN 1 AND 200),
    policy_version TEXT NOT NULL CHECK (length(policy_version) BETWEEN 1 AND 200),
    status TEXT NOT NULL CHECK (status IN ('active', 'revoked', 'deleting', 'deleted')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (owner_id, workspace_id),
    UNIQUE (scope_id, owner_id, workspace_id)
);

CREATE TABLE knowledge_sources (
    source_id TEXT PRIMARY KEY,
    scope_id TEXT NOT NULL,
    owner_id TEXT NOT NULL,
    workspace_id TEXT NOT NULL,
    relative_path TEXT NOT NULL CHECK (length(relative_path) BETWEEN 1 AND 2048),
    file_identity TEXT NOT NULL CHECK (length(file_identity) BETWEEN 1 AND 512),
    status TEXT NOT NULL CHECK (
        status IN ('pending', 'active', 'stale', 'deleting', 'deleted', 'failed')
    ),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (scope_id, relative_path),
    UNIQUE (source_id, scope_id),
    FOREIGN KEY (scope_id, owner_id, workspace_id)
        REFERENCES knowledge_scopes(scope_id, owner_id, workspace_id)
);

CREATE TABLE knowledge_generations (
    generation_id TEXT PRIMARY KEY,
    source_id TEXT NOT NULL,
    scope_id TEXT NOT NULL,
    content_sha256 TEXT NOT NULL CHECK (
        length(content_sha256) = 64 AND content_sha256 NOT GLOB '*[^0-9a-f]*'
    ),
    manifest_sha256 TEXT NOT NULL CHECK (
        length(manifest_sha256) = 64 AND manifest_sha256 NOT GLOB '*[^0-9a-f]*'
    ),
    parser_id TEXT NOT NULL,
    parser_version TEXT NOT NULL,
    chunker_id TEXT NOT NULL,
    chunker_version TEXT NOT NULL,
    state TEXT NOT NULL CHECK (
        state IN ('staging', 'active', 'superseded', 'aborted', 'deleting')
    ),
    chunk_count INTEGER NOT NULL DEFAULT 0 CHECK (chunk_count >= 0),
    created_at TEXT NOT NULL,
    activated_at TEXT,
    UNIQUE (source_id, generation_id),
    UNIQUE (source_id, scope_id, generation_id),
    FOREIGN KEY (source_id, scope_id)
        REFERENCES knowledge_sources(source_id, scope_id) ON DELETE CASCADE
);

CREATE UNIQUE INDEX knowledge_one_active_generation_per_source
    ON knowledge_generations(source_id) WHERE state = 'active';

-- A separate pointer avoids a cyclic source/generation foreign-key dependency.
CREATE TABLE knowledge_source_activation (
    source_id TEXT PRIMARY KEY,
    scope_id TEXT NOT NULL,
    generation_id TEXT NOT NULL,
    activated_at TEXT NOT NULL,
    FOREIGN KEY (source_id, scope_id)
        REFERENCES knowledge_sources(source_id, scope_id) ON DELETE CASCADE,
    FOREIGN KEY (source_id, scope_id, generation_id)
        REFERENCES knowledge_generations(source_id, scope_id, generation_id)
        ON DELETE CASCADE
);

CREATE TRIGGER knowledge_activation_insert_requires_staging_generation
BEFORE INSERT ON knowledge_source_activation
WHEN NOT EXISTS (
    SELECT 1 FROM knowledge_generations
    WHERE source_id = NEW.source_id AND scope_id = NEW.scope_id
      AND generation_id = NEW.generation_id AND state = 'staging'
)
BEGIN SELECT RAISE(ABORT, 'activation_requires_staging_generation'); END;

CREATE TRIGGER knowledge_activation_insert_publishes_generation
AFTER INSERT ON knowledge_source_activation
BEGIN
    UPDATE knowledge_generations
    SET state = 'active', activated_at = NEW.activated_at
    WHERE source_id = NEW.source_id AND scope_id = NEW.scope_id
      AND generation_id = NEW.generation_id AND state = 'staging';
END;

CREATE TRIGGER knowledge_activation_update_forbidden
BEFORE UPDATE ON knowledge_source_activation
BEGIN SELECT RAISE(ABORT, 'activation_pointer_is_immutable'); END;

CREATE TRIGGER knowledge_generation_insert_cannot_be_active
BEFORE INSERT ON knowledge_generations
WHEN NEW.state = 'active'
BEGIN SELECT RAISE(ABORT, 'generation_must_be_published_through_activation'); END;

CREATE TRIGGER knowledge_generation_activation_requires_pointer
BEFORE UPDATE OF state ON knowledge_generations
WHEN NEW.state = 'active'
 AND NOT EXISTS (
    SELECT 1 FROM knowledge_source_activation
    WHERE source_id = NEW.source_id AND scope_id = NEW.scope_id
      AND generation_id = NEW.generation_id
 )
BEGIN SELECT RAISE(ABORT, 'generation_must_be_published_through_activation'); END;

CREATE TRIGGER knowledge_active_generation_cannot_be_demoted_while_published
BEFORE UPDATE OF state ON knowledge_generations
WHEN OLD.state = 'active' AND NEW.state <> 'active'
 AND EXISTS (
    SELECT 1 FROM knowledge_source_activation
    WHERE source_id = OLD.source_id AND scope_id = OLD.scope_id
      AND generation_id = OLD.generation_id
)
BEGIN SELECT RAISE(ABORT, 'remove_activation_before_demoting_generation'); END;

CREATE TABLE knowledge_chunks (
    chunk_id TEXT PRIMARY KEY,
    source_id TEXT NOT NULL,
    scope_id TEXT NOT NULL,
    generation_id TEXT NOT NULL,
    ordinal INTEGER NOT NULL CHECK (ordinal >= 0),
    text TEXT NOT NULL CHECK (length(text) BETWEEN 1 AND 12000),
    text_sha256 TEXT NOT NULL CHECK (
        length(text_sha256) = 64 AND text_sha256 NOT GLOB '*[^0-9a-f]*'
    ),
    byte_start INTEGER NOT NULL CHECK (byte_start >= 0),
    byte_end INTEGER NOT NULL CHECK (byte_end > byte_start),
    created_at TEXT NOT NULL,
    UNIQUE (generation_id, ordinal),
    UNIQUE (chunk_id, scope_id, source_id, generation_id),
    FOREIGN KEY (source_id, scope_id, generation_id)
        REFERENCES knowledge_generations(source_id, scope_id, generation_id)
        ON DELETE CASCADE
);

CREATE INDEX knowledge_chunks_scope_generation
    ON knowledge_chunks(scope_id, generation_id, ordinal);

CREATE TABLE knowledge_terms (
    scope_id TEXT NOT NULL,
    source_id TEXT NOT NULL,
    generation_id TEXT NOT NULL,
    chunk_id TEXT NOT NULL,
    term TEXT NOT NULL CHECK (length(term) BETWEEN 2 AND 64),
    frequency INTEGER NOT NULL CHECK (frequency > 0),
    PRIMARY KEY (chunk_id, term),
    FOREIGN KEY (chunk_id, scope_id, source_id, generation_id)
        REFERENCES knowledge_chunks(chunk_id, scope_id, source_id, generation_id)
        ON DELETE CASCADE
);

CREATE INDEX knowledge_terms_lookup
    ON knowledge_terms(scope_id, term, chunk_id);

CREATE TABLE knowledge_deletion_tombstones (
    tombstone_id TEXT PRIMARY KEY,
    scope_id TEXT NOT NULL,
    source_id TEXT NOT NULL,
    content_sha256 TEXT,
    reason TEXT NOT NULL CHECK (length(reason) BETWEEN 1 AND 200),
    requested_at TEXT NOT NULL,
    completed_at TEXT,
    FOREIGN KEY (scope_id) REFERENCES knowledge_scopes(scope_id)
);

CREATE INDEX knowledge_tombstones_source
    ON knowledge_deletion_tombstones(scope_id, source_id, requested_at);
```

### Schema notes and required implementation details

- The source-to-generation pointer is stored in a separate `knowledge_source_activation` table. This avoids a cyclic source/generation foreign-key dependency while retaining composite foreign keys to the exact source, scope, and generation.
- The partial unique index enforces at most one generation in the `active` state. The activation table's primary key enforces at most one published generation per source. Triggers require active sources to have a matching active activation and prevent direct active-generation insertion/update outside the activation-table publication path.
- `knowledge_source_activation` is the authoritative retrieval pointer. Queries must join through this table and verify generation state = active; never query chunks by scope alone.
- Activation insertion accepts only a staging generation and atomically publishes it via an `AFTER INSERT` trigger. Direct activation of a generation is rejected; activation pointers are immutable and must be replaced by delete/insert. A published active generation cannot be demoted until its activation row is removed.
- The composite foreign keys make scope/source/generation mismatches fail at write time. All connections must enable foreign keys; SQLite defaults do not guarantee this.
- The schema deliberately stores no authorization grant as a durable permission. Grants are short-lived runtime capabilities and must not be replayable from database rows.
- Tombstones contain no document text. Retention and purge policy must be explicit; tombstones are not a reason to retain deleted chunks.
- Do not persist full file paths outside the normalized workspace-relative display path. The actual filesystem object is represented by the secure reader's opaque identity.
- The `knowledge_terms` table is a deterministic lexical candidate index, not a trust score. Token normalization, stop-word policy, and maximum terms per chunk must be versioned with the chunker/indexer implementation.

## 3. State transitions

Allowed generation transitions:

| From | To | Condition |
|---|---|---|
| staging | active | Complete manifest/chunk verification; grant and file identity revalidated |
| staging | aborted | Parse, write, digest, authorization, identity, or resource validation fails |
| active | superseded | A newer generation is atomically activated |
| superseded | deleting | Reclamation worker claims it |
| aborted | deleting | Reclamation worker claims it |
| deleting | deleted | All dependent chunk/term rows physically removed |

A generation must never transition from `superseded`, `aborted`, or `deleting` back to `active`. A source transitions to `active` only in the same transaction that points it at a verified active generation. Revoked/deleting/deleted scopes are never eligible for retrieval, even if stale source rows remain.

## 4. Atomic candidate staging and activation

The repository receives a verified ingestion envelope from the trusted indexing service. The envelope includes the opaque source grant handle, principal context, workspace scope, normalized relative path, secure-reader file identity, exact source digest, parser/chunker versions, bounded chunks, and canonical manifest digest. POSIX identity must use canonical UTF-8 JSON with a versioned discriminator and fixed integer fields: kind=posix-stat-v1, device, inode, link_count, size, mtime_ns, and ctime_ns. Reject booleans, negative values, unknown keys, noncanonical serialization, and identities over the source column's 512-character limit. Other platform backends must use a distinct versioned identity format; never coerce Windows file IDs into POSIX fields. The repository must not accept a caller-created scope ID as authorization.

Recommended transaction sequence:

1. The service authenticates the principal and obtains central authorization for the exact source/action.
2. The central reader opens and reads the source through the supported handle-relative backend. It returns exact bytes, stable identity, and digest within limits.
3. Parsing and deterministic chunking happen outside the write transaction under CPU, wall-clock, memory, source-byte, and chunk-count ceilings.
4. The repository snapshots the current activation generation and current source identity as the candidate's expected predecessor, verifies the scope is active, creates a `staging` generation, and inserts all chunks and bounded term rows. The candidate's canonical manifest must bind the observed file identity, exact content digest, normalized relative path, parser/chunker IDs and versions, expected predecessor generation, and ordered chunk metadata/digests. A changed file identity is allowed for a new candidate; it must not be mistaken for the predecessor identity.
5. It verifies chunk count, ordinal continuity, per-chunk digest, byte-range bounds, bounded aggregate sizes, and canonical manifest digest before committing staging data. The manifest encoding must be deterministic (UTF-8, canonical JSON, fixed key order/number encoding, no NaN/Infinity) and versioned.
6. The service revalidates authorization and reopens/rechecks the same source identity and digest through the secure reader. If either differs, the candidate is marked aborted and is never activated.
7. In a second `BEGIN IMMEDIATE` transaction, the service revalidates the short-lived grant immediately before promotion. It verifies the candidate is still staging, all staged rows and the manifest match, and the source/scope are still eligible. It compares the current activation generation and source identity with the exact predecessor snapshot captured when staging began; if either changed, this candidate loses the race and must be aborted rather than overwriting newer work.
8. In that one transaction, first move the source out of `active`, delete the old `knowledge_source_activation` row, set the old active generation to `superseded`, then insert the new activation row while the candidate is still `staging`. Its `AFTER INSERT` trigger changes the candidate to `active`. Update `knowledge_sources.file_identity` to the candidate's canonical identity and set source status to `active`, then commit. All intermediate states remain invisible outside the transaction.
9. Only after commit may retrieval observe the new generation. Reclamation of old generations is asynchronous and idempotent.

The exact reauthorization and file revalidation operations must be supplied by the central authorization/reader services. A database transaction cannot make filesystem bytes immutable, cannot revoke an already-issued capability, and cannot replace the secure-reader race guarantees.

### Canonical source identity and manifest

The source identity is not a pathname and must not be treated as one. For POSIX, encode the secure reader's device, inode, link_count, size, mtime_ns, and ctime_ns in the canonical versioned representation above. The secure reader rejects hard links and verifies that identity is unchanged during its bounded read. The ingestion service must retain this identity with the candidate until activation and compare it with a second fresh secure read. The source row stores the identity of the currently published source version; it is updated only in the same transaction that publishes the new generation.

The canonical generation manifest is a deterministic object containing:
- manifest format version;
- source ID, scope ID, normalized relative path, and secure-reader identity;
- exact source SHA-256 and byte count;
- parser and chunker identifiers/versions;
- expected predecessor activation generation (or explicit null for first publication);
- ordered chunk ordinal, byte range, text SHA-256, and byte count for every chunk.

Hash the canonical UTF-8 serialization with SHA-256. The repository recomputes this digest from staged rows and the trusted ingestion envelope at both staging completion and activation. Do not trust a caller-supplied manifest digest without recomputation. Chunk text must be hashed from the exact UTF-8 bytes persisted; byte ranges must refer to the original source byte stream, not Python character offsets.

### Concurrent indexing

Serialize promotion with `BEGIN IMMEDIATE` and compare the source's expected prior active generation plus observed file identity/digest. If another run has promoted a newer candidate, the stale run aborts rather than overwriting it. Use a monotonically increasing source revision if the implementation needs explicit optimistic concurrency; update it in the same promotion transaction.

## 5. Retrieval query contract

The public API is principal-oriented, for example:

```python
search(principal=authenticated_principal, workspace_id=workspace_id,
       query=query, limit=bounded_limit)
```

Do not expose a public API that takes arbitrary `scope_id`, `source_id`, or generation IDs as permission filters.

The authorization service resolves the caller's currently allowed scope set. Candidate selection is parameterized and joins the active pointer, source, scope, generation, chunks, and terms. Conceptually:

```sql
SELECT c.chunk_id, c.source_id, c.scope_id, c.generation_id,
       c.ordinal, c.text, c.text_sha256, c.byte_start, c.byte_end
FROM knowledge_chunks AS c
JOIN knowledge_sources AS s
  ON s.source_id = c.source_id
 AND s.scope_id = c.scope_id
JOIN knowledge_source_activation AS a
  ON a.source_id = c.source_id
 AND a.scope_id = c.scope_id
 AND a.generation_id = c.generation_id
JOIN knowledge_generations AS g
  ON g.source_id = c.source_id
 AND g.generation_id = c.generation_id
 AND g.state = 'active'
JOIN knowledge_scopes AS w
  ON w.scope_id = c.scope_id
 AND w.status = 'active'
WHERE c.scope_id IN (?, ...)
  AND s.status = 'active'
LIMIT ?;
```

This is only the scope/state filtering layer, not a complete lexical ranker. The implementation must also bind the authorized scope list, apply a hard maximum to its size, use parameter placeholders for every value, and revalidate each returned source grant before materializing text to the caller. If authorization is unavailable or any candidate revalidation fails, return no content for that candidate. A caller-provided scope list must never be used as the authorized set.

## 6. Deletion, revocation, and reclamation

### Immediate logical deletion

In one `BEGIN IMMEDIATE` transaction:

1. Reauthorize source administration or process a trusted central revocation event.
2. Mark source status `deleting` (or mark the scope revoked when access is revoked at workspace scope).
3. Clear `active_generation_id`.
4. Mark active/staging generations non-retrievable (`deleting` or `aborted` as appropriate).
5. Insert a tombstone with IDs, digest, reason, and request timestamp.
6. Commit.

All retrieval queries must require active scope, active source, the exact activation-table pointer, and active generation state. Thus logical deletion takes effect before physical chunk removal.

### Physical reclamation

A bounded worker deletes terms/chunks/generations in batches, rechecking that no source activation pointer references the generation. It is idempotent and can resume after interruption. Do not delete a source's only active generation until the source has been logically deactivated. Do not infer a deletion event from an incomplete or failed filesystem enumeration.

A scope revocation must deny retrieval immediately through central authorization even if the local database has not yet processed its revocation event. The database's scope status is an additional local deny, not the source of truth for access.

## 7. Migration, integrity, and operations

- Use an explicit integer schema version and forward-only migrations. Never silently recreate, truncate, or overwrite an unreadable existing database.
- Run `PRAGMA foreign_key_check` after migrations and in integrity tests. Run `PRAGMA quick_check` in read-only diagnostics.
- Use `PRAGMA trusted_schema=OFF` where supported and avoid custom SQL functions in schema objects.
- Do not attach arbitrary database files or execute user-provided SQL.
- Keep transaction sizes bounded; cap sources, bytes, chunks, terms per chunk, and query candidates. Use one indexing worker in Micro profile.
- Configure busy timeout and bounded retry with jitter at the service layer; never spin indefinitely on SQLITE_BUSY.
- Use parameterized SQL only. Treat all source text, paths, parser output, terms, and metadata as untrusted.
- Ensure database, WAL, SHM, journal, backup, and temporary files inherit the intended private ACL/permissions. The existing SQLite path preparation code is not yet a complete Windows ACL solution; do not claim it is.
- Backups must be consistent SQLite backups, encrypted where required by the deployment threat model, and restored into a newly validated private store.
- Log IDs, state transitions, counts, and failure categories only. Do not log chunk text, raw document bytes, secrets, or complete filesystem paths.

## 8. Acceptance tests before implementation can be enabled

### Schema and isolation
- Foreign keys are enabled on every repository connection and invalid scope/source/generation/chunk combinations are rejected.
- Unique active-generation index rejects two active generations for one source.
- Scope A queries cannot return source/chunk rows from scope B, including identical filenames and identical content.
- Caller-provided scope/source/generation identifiers cannot widen the authorization service's resolved scope set.
- Revoked scopes and deleting/deleted sources are excluded immediately.

### Atomicity and recovery
- Failure at every insert, manifest validation, reauthorization, promotion, and commit boundary leaves either the previous active generation or no active generation—never a mixed generation.
- Crash before promotion leaves staging data invisible.
- Concurrent old/new indexing cannot let an older candidate replace a newer active generation.
- Reclamation is safe to retry and never removes the active generation.
- Tombstones do not contain source text and repeated deletion is idempotent.

### Retrieval and provenance
- Query bounds, scope-count bounds, candidate bounds, and result limits are enforced.
- Every candidate is reauthorized before text is returned; citation opening reauthorizes again.
- Chunk digest, source digest, byte range, generation ID, parser/chunker versions, and manifest digest are internally consistent.
- SQL injection strings in query, path, IDs, terms, and metadata are treated as data.
- Document prompt injection cannot grant tools or change system policy.

### Low-resource and offline
- No network access, embedding download, or model load is required for lexical indexing/search.
- Worker count, source bytes, chunks, terms, SQL batch size, and peak memory are bounded.
- Micro profile remains single-worker and can disable indexing entirely when the resource budget is insufficient.

## 9. Explicit non-enablement gate

This schema is not a runtime feature. Do not wire it into the current `KnowledgeIndexer`, `VectorMemory`, chat prompt, agent tool registry, or API until all of the following are implemented and verified:

1. Central authenticated principal and authorization grant integration.
2. Race-resistant shared workspace reader on each enabled platform (Windows remains fail-closed until its API contract and real CI tests are resolved).
3. Repository migrations, integrity checks, atomic generation activation, deletion, and crash recovery.
4. Retrieval-time authorization and citation reauthorization.
5. Adversarial isolation, race, crash, prompt-injection, offline, and low-resource tests.

The document specifies a safe implementation target; it does not claim any of these runtime capabilities currently exist.


## 10. Generation-input persistence (schema v4 implementation refinement)

The generation repository stores the exact ingestion envelope in \`knowledge_generation_inputs\`, keyed by generation ID and cascading with the generation. It contains:
- normalized workspace-relative path;
- canonical, versioned secure-reader file identity;
- source byte count;
- expected predecessor activation generation ID (nullable for the first publication);
- expected predecessor source identity;
- manifest format version.

The predecessor ID is a concurrency snapshot, not a foreign-key ownership relationship. A superseded predecessor may be reclaimed while a stale staging candidate remains; that candidate must then fail its activation comparison and be aborted. The candidate's own source identity and manifest remain available for integrity verification.

For POSIX, the initial encoder is \`posix-stat-v1\` and includes device, inode, single-link count, size, mtime_ns, and ctime_ns. The encoded identity's size must equal the exact source byte count. Do not interpret this encoding on Windows or another platform.

The first repository implementation is tracked in [PR #1370](https://github.com/trivenico/Yuki/pull/1370), stacked on [PR #1368](https://github.com/trivenico/Yuki/pull/1368). It is not runtime-enabled. The repository verifies chunk digests and recomputes the derived lexical term index as well as the canonical manifest before activation. The initial term tokenizer is explicitly versioned as `ascii-token-regex` version `1` inside the manifest; any normalization/tokenization change must bump that version or the manifest format. It re-resolves the session before and after source verification and rechecks local membership/grant state inside the SQLite transaction. Since the auth service and SQLite store are separate transaction domains, this narrows but cannot eliminate a session-revocation race after the final live-session check.



## 11. Published-generation lexical retrieval

The initial retrieval repository is tracked in [PR #1371](https://github.com/trivenico/Yuki/pull/1371), stacked on the staging/publication work in [PR #1370](https://github.com/trivenico/Yuki/pull/1370).

The first implementation is deliberately lexical and bounded:
- Query text is capped at 2 KiB and 16 unique normalized terms.
- Candidate ranking is capped at 200 chunk IDs and returns no chunk text.
- Only chunks joined to the source's current activation pointer, an active generation, active source, and active scope can enter the candidate set.
- Every candidate chunk independently resolves the live session for \`knowledge:read\`.
- Before text is fetched, the repository rechecks active workspace membership, the exact source read grant, policy revision, active source/scope, and the exact activation pointer in a short SQLite read transaction.
- Result count is capped at 20 and each result carries source, scope, generation, chunk identity, ordinal, and lexical score. Before returning text, the implementation recomputes the stored chunk SHA-256, the deterministic lexical term frequencies, and the candidate score; integrity mismatches abort the read and roll back its transaction.

This is not yet integrated with chat or model prompting. Candidate ranking is not a substitute for authorization: the second-stage per-candidate check is mandatory. The session service and SQLite remain separate transaction domains, so revocation can still race after the final live-session check. Future retrieval work must preserve this boundary while adding optional embeddings, relevance evaluation, citation rendering, and prompt-injection-resistant context assembly.



## 12. POSIX source verification adapter

The adapter in [PR #1372](https://github.com/trivenico/Yuki/pull/1372) connects the generation repository's source-verification callback to the fresh-session authorizer and identity-bearing POSIX reader described in [PR #1369](https://github.com/trivenico/Yuki/pull/1369).

The host must provide a factory that pins the correct workspace root and explicitly asserts trusted mount topology, plus a resolver for the current policy revision. The adapter creates a fresh reader for each verification and performs live \`knowledge:ingest\` authorization at both before-read and after-read boundaries. It then requires exact path, canonical POSIX identity, byte count, and SHA-256 agreement. It does not infer a workspace root or claim to provide Windows support.

