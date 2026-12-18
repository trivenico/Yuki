# Knowledge Search application composition

## Runtime boundary

The Knowledge Search handler is registered in the same `GuardedToolRuntime` / `StructuredToolProtocol` used by the `AgentExecutionLoop`. The helper in `automation.knowledge_search_tool_adapter` adds the protected handler without changing or replacing the existing guarded runtime implementation.

The host must explicitly classify every pre-existing handler as context-required or legacy. `knowledge.search` is always added to the context-required set; it cannot be classified as legacy.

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


## Per-user tool schema exposure

Use `build_user_tool_schema_resolver(base_tools_for_user, can_use_knowledge_search)`
as the API's `tools_for_user` callback when the host wants the Knowledge Search
schema exposed selectively. The capability callback must return the literal
boolean `True` or `False`; missing, ambiguous, or exceptional policy decisions
must not expose the schema. The helper copies the base and Knowledge Search
schemas, enforces unique tool names, and preserves the API's 32-tool bound.
This is only a model-facing exposure gate: it does not grant access. Every call
still passes through the context-required guarded runtime, live-session
revalidation, workspace/source authorization, current-generation checks and
secure source verification. The host remains responsible for binding the
capability callback to its authoritative per-user policy.

## Paired owner-scoped API/runtime factories

`automation.knowledge_search_runtime.build_owner_knowledge_search_runtime(...)` now returns the two callbacks consumed by the authenticated conversation runtime:

- `agent_loop_for_owner(owner_id)`: resolves the trusted owner principal, derives that owner's tool schemas, verifies schema/handler name parity, and constructs the `AgentExecutionLoop` with Knowledge Search registered as context-required.
- `tools_for_user(user)`: exposes the Knowledge Search schema only when the host capability resolver returns literal `True`.

Wire both returned callbacks into the same `build_conversation_runtime(...)` call. The composition rejects owner/principal mismatches, duplicate Knowledge Search schema ownership, missing or extra handlers, and ambiguous capability results. The per-owner guarded policy also denies `knowledge.search` when that loop's capability decision was false, even if a model invents the tool name instead of receiving its schema.

The capability is evaluated independently when the API builds request schemas and when the owner-specific loop is constructed. If policy changes between those points, the schema/loop may differ, but the dispatch-time policy is authoritative: a denied loop cannot execute Knowledge Search. Host callbacks must be deterministic and read authoritative grants; revocation during an actual search is still enforced by the search handler's live-session and authorization-version rechecks.

This helper does not supply a default model, owner principal resolver, base tool handlers, authorization policy, workspace resolver, database, or filesystem roots. The embedding host must provide all of them and pass the returned callbacks together. Host integration and exact-head CI remain required before production enablement.