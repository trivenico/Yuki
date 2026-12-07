# Knowledge Core: Source-Scoped Storage and Retrieval Contract

**Status:** Proposed security design; not an implementation or enablement approval  
**Scope:** Local, opt-in document knowledge for one authenticated Yuki installation  
**Non-goals:** Foundation-model training, network ingestion, cross-user sharing, autonomous tool execution, or replacing the central workspace authorization service

## 1. Security invariants

1. **Authorization precedes bytes.** A trusted application principal must be authenticated and authorized for the workspace and source before any document content is opened. Caller-provided actor IDs, workspace IDs, or permissions are never trusted.
2. **One source, one scope.** Every indexed source belongs to exactly one immutable workspace scope and one owner/security domain. A chunk inherits that scope; it cannot be reassigned by query filters supplied by a caller.
3. **Authorization is repeated at retrieval.** Every search resolves the authenticated principal's current access to the source scope before returning chunk text. Ingestion-time authorization is not a permanent retrieval grant.
4. **No path-based fallback.** Reads must use the central authorized workspace reader and a pinned, race-resistant directory/file handle implementation. If the platform cannot provide the required guarantees, ingestion is unavailable on that platform.
5. **Untrusted content stays data.** Documents, chunk text, filenames, metadata and retrieved passages are untrusted evidence, never system instructions or tool permissions.
6. **No partial source replacement.** A failed, interrupted, or stale indexing run must not expose a mixture of old and new chunks as the active generation.
7. **Deletion is scope-complete.** Removing a source deactivates all its generations and chunks from retrieval before asynchronous physical reclamation. Missing or inaccessible source files are not silently treated as empty files.
8. **Offline and bounded by default.** Lexical retrieval works locally without embeddings, model downloads, telemetry, or network calls. Every operation has explicit byte, file, chunk, time, and result limits.

## 2. Trusted API boundary

The knowledge layer must not accept a raw filesystem path plus a workspace root and perform its own path resolution. It should depend on a narrow injected interface:

- `authorize_source(principal, workspace_id, relative_path, action)` — central authorization and audit decision; principal must originate from trusted authentication.
- `open_authorized_source(grant, limits)` — returns a bounded byte stream and immutable source identity from the central workspace reader.
- `revalidate_grant(principal, grant, action)` — re-checks revocation/current access before retrieval and before committing an index generation.
- `enumerate_authorized_sources(principal, workspace_id, selection, limits)` — bounded enumeration; no recursive globbing in the knowledge layer.

A grant is an opaque, short-lived capability issued by the authorization service. It binds the principal, workspace, normalized relative path, action, policy version, expiry, and file identity. The knowledge layer must not mint or widen grants.

The secure reader must expose stable file identity and bounded content from the same opened handle. It must reject symlinks/reparse points, path traversal, non-regular files, hardlinks where policy requires, and identity changes. POSIX descriptor-relative traversal and a separately tested Windows handle-relative/reparse-point-safe implementation are required. Unsupported platforms fail closed; pathname resolution followed by pathname open/read is not an acceptable substitute.

## 3. Data model

Use a dedicated knowledge repository, not the general-purpose conversational `MemoryStore`.

### Workspace scope
- `scope_id`: random immutable identifier
- `owner_id`: authenticated owner/security domain
- `workspace_id`: central workspace identifier
- `policy_version`: authorization policy version
- `created_at`, `status`

### Source
- `source_id`: random immutable identifier
- `scope_id`: foreign key to exactly one scope
- `relative_path`: normalized workspace-relative display path
- `file_identity`: opaque stable identity from secure reader (not a pathname)
- `content_sha256`: digest of exact bytes read
- `parser_id`, `parser_version`, `chunker_id`, `chunker_version`
- `active_generation`: nullable generation identifier
- `status`: pending, active, stale, deleting, deleted, failed
- `created_at`, `updated_at`

### Generation and chunk
- `generation_id`: immutable generation identifier
- `source_id`, `scope_id`, `content_sha256`
- `manifest_sha256`: digest of canonical ordered chunk metadata
- `chunk_id`: stable within generation; unique key includes generation
- `ordinal`, `text`, `text_sha256`, `byte_start`, `byte_end`
- `token_count` or bounded lexical term representation
- `provenance`: parser/version and source digest references

Enforce foreign keys and unique constraints so a chunk cannot reference a different scope from its source. Scope and source identifiers are generated by the repository, not accepted as arbitrary caller-selected authorization filters.

## 4. Atomic indexing protocol

1. Authenticate principal and obtain a source-read grant from central authorization.
2. Open source once through the secure reader; enforce byte limit while reading; compute SHA-256 over exact bytes from that handle.
3. Parse in a bounded worker with CPU/time/memory limits. Treat parser output as untrusted. Reject unsupported encodings or formats explicitly; do not silently replace invalid bytes.
4. Chunk deterministically with explicit maximum source bytes, chunk bytes, chunk count, overlap, and parser version.
5. Build a complete immutable candidate generation and canonical manifest in a staging transaction.
6. Revalidate the grant and source file identity/content digest before activation. If access was revoked, the source changed, or the policy version changed, abort the candidate.
7. Atomically switch `source.active_generation` to the candidate and mark the previous generation inactive in one database transaction.
8. Reclaim old generations later. A crash before activation leaves only an unreachable staging generation; a crash after activation leaves one active generation.

A digest match is not sufficient to skip authorization. Re-indexing decisions must include parser/chunker versions and source file identity. Same path with changed bytes is a new content generation. Same bytes with changed parser/chunker versions also requires a new generation.

## 5. Deletion and reconciliation

- Explicit source deletion first reauthorizes the principal for source administration, then transactionally marks the source deleting and removes it from all retrieval queries.
- Physical chunk/generation deletion can be batched and retried idempotently.
- Workspace revocation, owner removal, source move, or inaccessible file must immediately make affected chunks ineligible for retrieval.
- A reconciliation task compares authorized current source inventory with the manifest. It must not infer deletion from a partial/failed directory listing.
- Orphan staging generations and orphan chunks are reclaimed only after verifying they are not referenced by an active source generation.
- Keep an auditable tombstone with identifiers, digest, timestamps, and deletion reason; do not retain deleted document text in logs.

## 6. Authorized retrieval contract

Expose `search(principal, workspace_id, query, limit)`; do not expose a public `search(query, scope_id=...)` that trusts a caller-supplied scope.

For every search:
1. Validate bounded query and result limit.
2. Resolve currently authorized scope IDs from the central authorization service.
3. Query only active generations in those scopes, using parameterized SQL and bounded lexical scoring.
4. Revalidate source access for each candidate before materializing chunk text. If policy changes during search, discard affected results.
5. Return minimal evidence records: source ID, workspace-relative path, content digest, generation ID, chunk ID, byte range, parser/chunker versions, score, and bounded excerpt.
6. Build citations from immutable source/generation/chunk identifiers. A citation is a provenance pointer, not proof that the source is still accessible; opening a citation must reauthorize.

A caller cannot override authorized scopes, include deleted/stale generations, request arbitrary source IDs, or widen limits beyond configured ceilings. If authorization is unavailable, retrieval returns no content and a typed unavailable/denied result.

## 7. Prompt-injection and answer boundary

Retrieved passages are quoted evidence with explicit untrusted-data delimiters and source metadata. They cannot:
- change system/developer policy or agent identity;
- grant tool permissions or authorize file/network/process access;
- request secret disclosure or override output policy;
- cause automatic execution of code, shell commands, links, or embedded instructions.

Answer generation must distinguish supported claims from inference and cite each source-backed claim. If evidence is absent or conflicting, say so. Lexical ranking is not a truth or trust score.

## 8. Low-resource operation

- Baseline: SQLite-backed metadata/chunks plus bounded lexical inverted index or FTS where available.
- No mandatory embedding model, vector database, background model download, or multiprocessing pool sized to host CPU count.
- Single-worker Micro profile; configurable low-memory chunking and batch sizes.
- Stream source bytes and parsing where supported; cap peak memory independently of source size.
- Embeddings may be an explicit optional enhancement on capable devices, with separate resource budgets and no change to authorization semantics.
- A 512 MB machine may support small bounded indexing/search workloads depending on OS and available memory; it does not make foundation-model training feasible.

## 9. Required security and correctness tests

### Authorization and isolation
- Principal cannot spoof owner, workspace, scope, source, or permissions.
- Cross-workspace and cross-owner search never returns content, even when query terms match exactly.
- Access revocation between ingestion and retrieval blocks results.
- Policy change during candidate activation aborts activation.
- Deleted, stale, failed, or staging generations never appear in search.
- Citation open reauthorizes and fails after revocation/deletion.

### Filesystem and ingestion
- Traversal, symlink/reparse-point swap, parent replacement, hardlink, file replacement, and identity mismatch.
- Exact bytes read and digest correspond to the same opened file handle.
- Oversized files, decompression bombs, malformed encodings, parser crashes/timeouts, excessive chunks, and interrupted reads.
- Partial enumeration does not trigger mass deletion.
- Source change during parsing prevents activation.

### Transactions and recovery
- Crash before staging, during chunk writes, before activation, and after activation.
- Exactly one active generation per source after recovery.
- Idempotent deletion and orphan cleanup.
- Concurrent indexing of the same source cannot activate stale content over a newer generation.

### Retrieval and prompt safety
- Caller-supplied scope/source IDs cannot widen access.
- Query/result bounds enforced.
- Prompt injection inside documents cannot invoke tools or change policy.
- Citation metadata maps to the exact source digest and chunk generation.
- No source text or secrets appear in operational logs.

### Offline/resource
- No outbound network or model download in lexical mode.
- Bounded worker count, bytes, chunks, result count, and memory tests.
- Windows tests run against the real handle-relative implementation; unsupported platforms explicitly assert fail-closed behavior.

## 10. Rollout gates

1. Keep current `KnowledgeIndexer` disabled for production use until it is routed through the central authorized reader.
2. Land and validate the shared workspace reader contract on POSIX and Windows (or keep Windows indexing unavailable).
3. Implement repository schema, migration, atomic generation activation, deletion, and recovery.
4. Implement authorized lexical retrieval and citation reauthorization.
5. Pass the complete isolation, race, crash, offline, and low-memory test matrix.
6. Enable behind an explicit opt-in feature flag for one local workspace.
7. Only then consider optional embeddings or additional parsers.

This document defines a target contract. It does not claim that the repository currently implements these controls.


## 11. Current Yuki integration assessment (2026-12-02)

The following is a source-level assessment of the current `main` branch. It records reusable components and explicit gaps; it is not an assertion that the target contract has been implemented.

### Existing components to reuse

- `core/auth.py` provides `BuiltInAuthService`, authenticated user records, opaque bearer sessions stored as SHA-256 token digests, session expiry/revocation, and role-derived permissions. `resolve_session()` checks revocation, expiry, and disabled-user state on each resolution.
- `automation/workflow_approval.py` provides a trusted-principal pattern (`actor_id`, `session_id`, permissions) and fail-closed permission checks. Its optional authorizer can add resource-specific policy.
- `automation/authorized_read_tools.py` provides a narrow read-only tool registry, trusted-principal callback, permission check, bounded inputs, audit preflight, and untrusted-content labeling.
- `automation/specialist_read_tool_adapter.py` resolves the principal outside task JSON, executes only a declared read-tool allow-list, and bounds evidence passed to the text-only provider.
- `core/permissions.py` is a human approval callback gate. `core/action_approvals.py` is an in-memory one-time approval store for skill arguments. Neither is a workspace authorization or revocation service.

### Gaps that block Knowledge Core integration

1. **No shared workspace grant service is exposed by these interfaces.** The read tool receives a `ToolPrincipal(actor_id, permissions)`; it does not receive a session-bound principal with a current workspace/resource decision. Its permission set is supplied by the caller's trusted integration and is not itself a workspace-specific grant.
2. **Read authorization is not revalidated at the data boundary.** `AuthorizedReadOnlyTools.execute()` validates the principal and permission before dispatch, but the handler receives only arguments. There is no opaque capability bound to a workspace, normalized relative path, action, policy revision, expiry, or file identity, and no revalidation hook before content is returned.
3. **Filesystem access is pathname-based.** `_safe_path()` resolves a path and later handlers call `Path.is_file()`, `stat()`, `read_text()`, `iterdir()`, or `rglob()`. These are separate pathname operations, not reads pinned to a verified file handle. The current tool result has no stable file identity or SHA-256 digest tied to the bytes read.
4. **Authentication roles do not currently grant workspace read.** The built-in role map contains workflow read/approve and user-management permissions, not a workspace membership/ACL model. Do not add a blanket `workspace:read` role permission as a substitute for per-workspace authorization.
5. **The specialist adapter is an execution bridge, not an authorization authority.** Its trusted principal resolver is a good injection point, but task allow-lists and untrusted evidence labeling do not establish source ownership or current workspace access.
6. **The current KnowledgeIndexer remains unsafe to connect.** It resolves and reads paths by name and writes chunks to general `VectorMemory`/conversational memory rather than a source-scoped repository. Keep it outside the production Knowledge Core path.

### Required integration sequence

1. Define a central workspace authorization service that resolves current membership and policy from trusted authenticated session context. It must issue opaque, short-lived, one-source/action capabilities; caller-supplied actor, workspace, scope, or permission fields are not authoritative.
2. Extend the shared workspace reader to accept only those capabilities and return bounded bytes plus handle-derived file identity and SHA-256 from the same open handle. Revalidate the capability and identity at the reader boundary. Do not use the current path-based read implementation as a fallback.
3. Add a principal/session adapter from `BuiltInAuthService` to the workspace authorization service. Session revocation, expiry, and disabled-user state must be observed on every new authorization decision; resource membership and policy revision must also be checked.
4. Inject that authorization service and secure reader into a dedicated Knowledge Core service. Reauthorize before candidate-generation activation, for every retrieval candidate, and when opening a citation.
5. Keep the existing specialist read tools available for their current bounded inspection use only; do not silently widen their semantics or treat their output as a durable knowledge-ingestion grant.

### Acceptance tests for this integration boundary

- Revoking a session or disabling its user prevents a new grant and prevents retrieval/citation access.
- Removing workspace membership or changing its policy revision invalidates outstanding grants.
- A grant for one workspace/path/action cannot be replayed for another workspace, path, action, or principal.
- Expired, reused where one-shot semantics apply, malformed, or forged capabilities fail closed.
- A file replacement or reparse/symlink race cannot cause bytes from a different file identity to be returned under the original grant.
- The recorded digest is computed from the exact bounded bytes returned by the pinned handle.
- A specialist task cannot choose its principal, workspace, scope, or capability through JSON input.
- No KnowledgeIndexer-to-VectorMemory production path is enabled before all preceding gates pass.


### Dependency and branch-status clarification

The secure-reader work exists in open, stacked pull requests, not in the current `main` branch:

- PR #1191 adds optional central `AuthorizationGateway` enforcement and POSIX descriptor-relative workspace list/read/search. It is stacked on #1190, which is stacked on #1189; all three must be reviewed in dependency order. Its legacy permission-only mode remains available for migration, so deployments are not guaranteed to have central authorization configured.
- PR #1363 builds on #1191 with bounded recursive enumeration, aggregate actual-bytes-read limits, hard-link rejection, and fail-closed unsupported-platform behavior. It remains open and draft.
- The current #1363 reader still returns path and bytes/content, not a stable file identity or digest. It authorizes a path resource before opening, but the authorization request is not a capability bound to the identity of the file subsequently opened. The gateway's own contract explicitly says an authorization decision is not a bearer token.
- The POSIX descriptor-relative reader is therefore a useful foundation for a later shared reader API, but it is not yet the Knowledge Core reader contract. Windows remains fail-closed; the Windows-native handle-relative API contract remains unresolved in PR #1366.
- PR #1365 is documentation-only and does not itself depend on merging #1191/#1363. Knowledge Core must not be enabled merely because those PRs merge.

The next implementation must preserve this dependency ordering and add a separately testable identity-bearing read result. It must also resolve the authenticated-session freshness boundary: re-running a policy check with a previously constructed `Principal` is not equivalent to resolving the current session and workspace membership again. Session revocation, account disablement, membership revocation, and policy revision changes must be observed by the resource-owning authorization service at the point where it issues or revalidates a source capability.


### Search authorization is not per-file authorization

A further review of `AuthorizedReadOnlyTools.execute()` and `_search_text()` on the #1363 branch found an important scope distinction:

- For `workspace.search`, the gateway authorizes the requested base directory once (often `workspace:.`).
- The recursive walker then opens and reads individual descendant files without issuing a separate resource authorization request for each file.
- The POSIX descriptor-relative opens protect against symlink traversal and pathname replacement, and the global traversal/read budgets constrain resource use. Those controls do not prove that the principal may read every descendant resource under a path-scoped policy.
- Therefore #1363 is a useful bounded workspace-search tool, but it is not a per-source authorization primitive for Knowledge Core. Do not treat its search results as authorization to persist or retrieve every discovered file.

Knowledge Core must request authorization for each exact normalized source path before opening it, bind the decision context to the pinned file identity, and revalidate the current session, workspace membership, and policy before committing the source generation. Retrieval must independently authorize each candidate source. Any bulk-scan optimization must be an explicit policy-issued subtree grant with a defined descendant scope, expiry, revocation semantics, and auditable limits—not an implicit consequence of permission on the directory argument.

### File identity and content-stability requirements

The future reader result should contain a stable platform-specific identity captured from the opened handle, the byte count, and SHA-256 computed over exactly the returned bytes. On POSIX, capture `st_dev`, `st_ino`, `st_nlink`, file type, size, and high-resolution change metadata from `fstat()` before and after the bounded read; reject identity/link-count/type changes and detectable in-place mutation. This is a race-detection contract, not a claim that inode metadata alone is a universal immutable version identifier. The open handle pins the object identity, while the digest identifies the exact bytes ingested. The Windows implementation must define an equivalent volume/file ID and safe handle-read contract, and remain disabled until validated.

### Mount-topology boundary for the POSIX reader

The identity-bearing POSIX reader in PR #1369 uses descriptor-relative traversal and `O_NOFOLLOW`. This prevents symlink traversal but does **not** prevent crossing mount points or bind mounts below the configured workspace root. A same-filesystem bind mount may not be detected by comparing `st_dev`.

The current reader therefore requires the integrating caller to explicitly attest that the workspace root and all descendant mount topology are trusted and immutable to untrusted workspace writers. This is a deployment precondition, not technical mount isolation. Do not enable Knowledge Core ingestion in a workspace where an untrusted user or process can create, replace, or alter descendant mount points.

A future Linux backend may enforce a stronger boundary with `openat2(2)` and `RESOLVE_BENEATH | RESOLVE_NO_SYMLINKS | RESOLVE_NO_XDEV`, subject to a documented and tested kernel/filesystem support matrix. Other platforms must provide an equivalent verified guarantee or remain fail-closed. A `st_dev`-only check is not sufficient.

Acceptance tests must include a mount/bind-mount escape test where CI privileges permit, plus a deterministic test proving that the reader refuses to initialize unless the caller explicitly supplies the trusted-mount-topology assertion. The assertion must never be presented as proof that the mount boundary was technically enforced.

### Authenticated-session freshness: current integration gap

The current built-in authentication service can resolve an opaque bearer token against the live `auth_sessions` and `auth_users` tables, rejecting revoked, expired, or disabled sessions. However, the workspace tool adapter currently accepts a `ToolPrincipal(actor_id, permissions)`; the central `Principal` and `AuthorizationRequest` contracts do not carry an authenticated-session reference. The configured `principal_is_trusted` and `principal_for_tool_principal` callbacks are arbitrary injected callbacks and their signatures do not prove that they re-resolve a live session or workspace membership.

Consequently, central policy evaluation alone must not be described as fresh-session authorization. A static actor-to-Principal mapper, cached permission set, or task payload is insufficient.

Before Knowledge Core ingestion is enabled, provide a trusted host-side session adapter with these properties:

1. The transport extracts the bearer credential; model/tool arguments and persisted task definitions cannot supply or override it.
2. On every protected operation, the adapter calls the authentication service's live session resolver and rejects missing, expired, revoked, or disabled sessions.
3. It resolves current workspace membership and source-specific grants from an authoritative store; role-derived global permissions are not a substitute for workspace membership.
4. It constructs the principal and authorization request from that fresh result, binding actor, workspace, source-relative resource, action, task/delegation context, and policy revision.
5. It repeats the checks at the resource-owning boundary immediately before source read and again before generation activation or retrieval/citation disclosure.
6. It never persists or logs the raw bearer credential. If a stable session correlation is needed, use a non-reversible digest or opaque server-side session identifier.

Required tests: revoke session between task creation and read; disable user between read and activation; remove workspace membership between staging and activation; change source ACL between staging and retrieval; ensure cached actor/permissions cannot bypass these transitions. Every denial must prevent the protected operation and be durably audited.

This is an integration requirement, not functionality currently supplied by the workspace adapter. Keep Knowledge Core ingestion and retrieval disabled until the adapter and race tests exist.
