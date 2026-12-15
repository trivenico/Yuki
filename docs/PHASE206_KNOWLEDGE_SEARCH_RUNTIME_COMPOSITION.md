# Knowledge Search application composition

## Runtime boundary

The Knowledge Search handler is registered in the same `GuardedToolRuntime` / `StructuredToolProtocol` used by the `AgentExecutionLoop`. The helper in `automation.knowledge_search_tool_adapter` adds the protected handler without changing or replacing the existing guarded runtime implementation.

The host must explicitly classify every pre-existing handler as context-required or legacy. `knowledge.search` is always added to the context-required set; it cannot be classified as legacy.

## Shared provider runtime injection seam

`build_provider_application_runtime(..., tool_protocol=...)` accepts an explicitly composed `StructuredToolProtocol` from trusted host code. This is the supported seam for adding reviewed, context-bound tools to the shared provider loop without changing its execution boundary.

When omitted, the provider runtime still constructs an empty `GuardedToolRuntime` with `DenyAllTools`; no model-proposed tool can execute. A supplied protocol must already enforce complete handler classification, trusted execution context for protected handlers, explicit policy authorization and audit behavior. The provider runtime validates the protocol type but does not invent policies, infer identities, or grant capabilities.

The web launcher must not supply a permissive protocol until it has constructed the private Knowledge Core database, live authentication callbacks, membership/source grants, trusted workspace roots, mount attestation, pinned parser verifier, durable audit and per-user tool schema exposure. The new seam is an integration point, not an enablement switch.

## Composition

The host constructs the Knowledge Core repository with all three required trust callbacks:

- `authorize`: invokes `FreshWorkspaceAuthorizer.authorize` using the supplied live session token, workspace, source, action and current policy revision.
- `verify_source`: invokes `PosixKnowledgeSourceVerifier`, backed by a fresh POSIX secure reader and an authoritative policy-revision resolver.
- `verify_parsed_chunks`: invokes the trusted, version-pinned parser and confirms the staged chunks exactly match its output.

The workspace resolver passed to `KnowledgeSearchTool` is host-owned. It must resolve the user's selected/primary workspace from authoritative server-side session or membership state. It must not read a workspace ID from model arguments. If the host cannot resolve exactly one permitted workspace for this request, it must raise or return no workspace and deny the operation.

Example protocol composition after those dependencies have been constructed:

```python
from automation.knowledge_search_tool_adapter import build_knowledge_search_protocol
from core.agent_execution_loop import AgentExecutionLoop

tool_protocol, knowledge_search_schema = build_knowledge_search_protocol(
    existing_tool_handlers,
    tool_policy,
    auth_service,
    knowledge_generation_repository,
    workspace_resolver=trusted_workspace_resolver,
    context_required_tools=existing_context_required_names,
    legacy_tools=explicit_legacy_names,
    audit=tool_audit,
)

agent_loop = AgentExecutionLoop(agent_model, tool_protocol)
```

The application passes this `agent_loop` to `build_conversation_runtime`. The caller's `tools_for_user(user)` function adds `knowledge_search_schema` only for users whose host-side capability policy permits Knowledge Search. The agent loop independently rejects calls for tools not exposed in the current request, and the guarded runtime independently requires the trusted `ToolExecutionContext`.

## Security invariants

- Actor and bearer session are sourced only from `ToolExecutionContext`; never from model arguments.
- The model schema exposes only `query` and `limit`; workspace, actor, session and permissions are not arguments.
- Workspace selection is host-resolved and fail-closed.
- The repository checks live session/resource authorization and local workspace membership/source grants for each candidate, verifies the currently published generation, and re-reads source bytes through the secure verifier before releasing text.
- The adapter re-resolves the live session after retrieval and rejects actor or authorization-version changes.
- Tool policy and per-user schema exposure are separate gates; both must permit the operation.

## SQLite authorization callback composition

When the Knowledge Core v4 authorization tables are the authoritative membership and source-grant store, the host can use `build_sqlite_knowledge_authorization_callbacks(connection_factory)` to construct the membership, policy-revision and durable audit callbacks. The factory opens and closes a fresh connection for each check or audit write; the connection factory must target the same private, migrated database and must not return a shared connection. The generation repository still receives its own caller-managed connection.

This removes the need to duplicate the grant query and audit insert in host glue. It does not decide workspace selection, filesystem roots, mount topology, or parser trust, and it does not replace live session resolution. The host must still bind `resolve_session` to its authoritative authentication service and must expose a workspace only after its own request-scoped capability policy permits it.

## Source-read policy race behavior

The POSIX source verifier resolves the current policy revision immediately before and after each read and requires both values to match. If a workspace policy changes during the read, verification fails closed and the caller must retry as a fresh operation under the new policy. A successful authorization under a different second revision is not treated as continuity of the original read.

## Not yet a production deployment

The helper composes the protected handler into the existing guarded protocol, but the embedding application still owns construction of the authoritative database connections, grant/audit callbacks, per-workspace reader factory, parser verifier, workspace resolver, per-user schema exposure and provider model. No default filesystem root, database, membership policy, parser, or workspace is inferred by this integration. Exact-head CI and host-specific integration tests are required before enabling the tool in a deployed application.


## Explicit host dependency factory

`knowledge.runtime_dependencies.build_knowledge_core_read_dependencies(...)` now composes the read-side objects:

- `FreshWorkspaceAuthorizer` from the live session resolver, authoritative membership/resource callback and durable authorization audit callback.
- `PosixKnowledgeSourceVerifier` with a fresh `PosixSecureSourceReader` per verification and a host-provided policy-revision resolver.
- `KnowledgeGenerationRepository` using the caller-owned, already-migrated SQLite connection and the trusted parser verifier.

The factory requires `trusted_mount_topology=True` as an explicit host attestation, validates source byte limits, and rejects a connection already inside a transaction. It does not create or migrate a database, infer filesystem roots, or provide default authorization callbacks. The caller remains responsible for private connection lifecycle and avoiding concurrent use of the same SQLite connection across requests.

Example:

```python
from knowledge.runtime_dependencies import build_knowledge_core_read_dependencies

knowledge = build_knowledge_core_read_dependencies(
    knowledge_db,
    resolve_session=auth_service.resolve_session,
    membership_check=authoritative_membership_check,
    authorization_audit=durable_authorization_audit,
    workspace_root_resolver=trusted_workspace_root,
    policy_revision_resolver=current_policy_revision,
    verify_parsed_chunks=trusted_parser_verifier,
    trusted_mount_topology=host_mount_topology_is_attested,
)
```

Pass `knowledge.repository` to `build_knowledge_search_protocol`, then add the returned schema to eligible requests only. These host callbacks must be implemented and tested against the actual application's identity, workspace and storage systems before enabling the capability.


## Local CLI lifecycle boundary

The canonical launcher exposes the isolated schema lifecycle:

```bash
python main.py knowledge status
python main.py knowledge init
python main.py knowledge verify
```

`verify` opens the existing database in SQLite read-only mode and reports the
schema version, `PRAGMA integrity_check`, and `PRAGMA foreign_key_check`.
It returns a non-zero status when the database is missing, the schema version
is unsupported, integrity is not clean, or foreign-key violations are present.
It never initializes, migrates, or repairs the database. Use `init` only as an
explicit operator action after reviewing the current database state.

The database is stored below the private desktop data root at
`.yuki/knowledge/knowledge.sqlite3` (or the configured desktop data root).
Initialization uses the versioned schema verifier/migrator and fails on an
unrecognized or structurally inconsistent schema. Status opens an existing
database read-only. These commands do not ingest files, resolve a workspace,
or enable model-facing search.

Knowledge search remains disabled in the default chat runtime. Enabling it
requires a concrete authenticated request context, authoritative workspace
selection and grants, durable audit writes, a trusted mount-topology
attestation, a pinned parser verifier, and per-request capability/schema
exposure. The CLI schema commands are operational groundwork, not a claim that
those host trust boundaries have been configured.


The host dependency factory now also enforces the database prerequisites at
composition time: PRAGMA user_version must equal schema version 4 and
PRAGMA foreign_keys must be enabled on the caller-owned generation connection.
This is checked independently of the CLI migration path, so an incorrectly
configured connection cannot silently weaken referential-integrity guarantees.
Regression tests cover both an outdated schema version and disabled foreign
keys. This remains a prerequisite check, not a substitute for private database
file permissions, trusted workspace selection, or per-request authorization.
