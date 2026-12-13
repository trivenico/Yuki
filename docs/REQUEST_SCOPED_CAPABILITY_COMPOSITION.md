# Request-scoped guarded capability composition

## Purpose

Authenticated API requests may expose different tool schemas to different users. The schema list and executable handlers must therefore be selected as one trusted capability binding, not independently configured callbacks.

## Composition contract

An embedding API host may pass `tool_capability_for_user(user)` to `YukiConversationAPI`. It returns an immutable capability object with:

- `protocol`: a `StructuredToolProtocol` containing guarded handlers.
- `tools_for_user(user)`: the schemas this authenticated user is currently permitted to see.

The API snapshots and validates the schemas, then verifies every advertised function name exists in the protocol's immutable registered-handler set. It passes both the schema snapshot and that exact protocol through `ConversationService` into `AgentExecutionLoop`. The agent loop repeats the registration check immediately before the model call and dispatches through the request protocol.

The legacy `tools_for_user` callback remains supported for deployments whose tools are already registered in the conversation loop's default protocol. The two API configuration modes are mutually exclusive. The default remains an empty schema list and deny-all local runtime.

## Knowledge Search

`build_knowledge_search_capability(...)` returns the matching protocol/schema provider pair. A host can supply the capability object to the API factory without separately wiring its protocol and schema callback.

This does **not** automatically enable Knowledge Search. The host must still provide live session validation, trusted workspace membership and root resolution, durable authorization auditing, a private migrated Knowledge Core database, trusted mount topology, and parser/source verification dependencies. Any missing or failing dependency must deny the operation. Do not advertise the capability until the complete host composition has been acceptance-tested.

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
