# Request-scoped guarded capability composition

## Purpose

Authenticated API requests may expose different tool schemas to different users. The schema list and executable handlers must therefore be selected as one trusted capability binding, not independently configured callbacks.

## Composition contract

An embedding API host may pass `tool_capability_for_user(user)` to `YukiConversationAPI`. It returns a capability object with a stable protocol binding and these members:

- `protocol`: a `StructuredToolProtocol` containing guarded handlers.
- `tools_for_user(user)`: the schemas this authenticated user is currently permitted to see.

The API snapshots and validates the schemas, then verifies every advertised function name exists in the protocol's immutable registered-handler set. It passes both the schema snapshot and that exact protocol through `ConversationService` into `AgentExecutionLoop`. The agent loop repeats the registration check immediately before the model call and dispatches through the request protocol.

The legacy `tools_for_user` callback remains supported for deployments whose tools are already registered in the conversation loop's default protocol. The two API configuration modes are mutually exclusive. The default remains an empty schema list and deny-all local runtime.

## Knowledge Search

`build_knowledge_search_capability(...)` returns the matching protocol/schema provider pair. A host can supply the capability object through `tool_capability_for_user=lambda user: capability` on `YukiConversationAPI`, without separately wiring its protocol and schema callback.

This does **not** automatically enable Knowledge Search. The host must still provide live session validation, trusted workspace membership and root resolution, durable authorization auditing, a private migrated Knowledge Core database, trusted mount topology, and parser/source verification dependencies. Any missing or failing dependency must deny the operation. Do not advertise the capability until the complete host composition has been acceptance-tested.

## Shared runtime wiring

The shared `build_conversation_runtime(...)` factory accepts
`tool_capability_for_user` and forwards it to `YukiConversationAPI`.
It is mutually exclusive with the legacy `tools_for_user` callback.
This keeps the public application composition path aligned with the
request-scoped protocol/schema binding rather than requiring an embedder to
construct a separate ASGI wrapper.

A host can use `build_authenticated_action_protocol(...)` from
`core.action_gateway` as the capability's protocol. The gateway requires
context-aware handlers, actor/tool authorization and durable pre-action audit.
See `docs/AUTHENTICATED_ACTION_GATEWAY.md` for its exact failure contract.

## Minimal host wiring example

After constructing the repository and guarded capability with the authoritative host callbacks:

```python
capability = build_knowledge_search_capability(
    existing_tool_handlers,
    tool_policy,
    auth_service,
    knowledge.repository,
    workspace_resolver=trusted_workspace_resolver,
    context_required_tools=existing_context_required_names,
    legacy_tools=explicit_legacy_names,
    enabled_for_user=host_allows_knowledge_search,
    audit=tool_audit,
)

# The conversation service's default loop remains deny-all for this capability.
# The authenticated API resolves the capability for each authenticated request.
api = YukiConversationAPI(
    auth_service,
    conversation_service,
    tool_capability_for_user=lambda user: capability,
)
```

The API verifies that each user's advertised schema name is registered in
that exact capability protocol before invoking the model. The host callback
may return different capability objects per user when policy or handler sets
differ; it must never return a capability selected from model-controlled
arguments. The capability's own `tools_for_user(user)` gate remains the
authoritative schema exposure check.

## Security properties

- User-visible schemas are copied before dispatch.
- A schema without a registered guarded handler fails closed before a model request.
- A request protocol cannot silently fall back to the application's default protocol.
- Existing request-scoped `ToolExecutionContext` still carries authenticated actor, session token and request ID out-of-band.
- Context-required handlers still revalidate the live session and current resource grants.
- Both streaming and non-streaming authenticated chat paths use the same binding resolver.
- Local CLI runtime remains deny-all unless an explicitly reviewed composition supplies guarded handlers.

## Operational status

This is an integration contract and regression-tested code path, not a production deployment attestation. The current PR remains draft; CI and real-host acceptance must pass on the exact release commit before this capability is enabled in production.
