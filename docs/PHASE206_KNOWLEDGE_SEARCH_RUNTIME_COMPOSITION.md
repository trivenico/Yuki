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

## Not yet a production deployment

The helper composes the protected handler into the existing guarded protocol, but the embedding application still owns construction of the authoritative database connections, grant/audit callbacks, per-workspace reader factory, parser verifier, workspace resolver, per-user schema exposure and provider model. No default filesystem root, database, membership policy, parser, or workspace is inferred by this integration. Exact-head CI and host-specific integration tests are required before enabling the tool in a deployed application.
