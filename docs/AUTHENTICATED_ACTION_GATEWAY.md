# Authenticated action gateway

## Purpose

Yuki has several execution surfaces: authenticated conversation tools, local specialist handlers, skill adapters and future scheduled/delegated work. They must not independently decide whether an action is allowed. This module provides a shared request-scoped dispatch boundary for protected tools.

## Contract

`core.action_gateway.AuthenticatedActionGateway` subclasses `GuardedToolRuntime`, so it remains compatible with `StructuredToolProtocol` and the existing request-scoped capability composition.

Composition requires:

- A non-empty explicit handler map.
- Every handler implements `invoke_with_context(argument, ToolExecutionContext)`; legacy handlers are rejected.
- An authorization callback that validates the actor, current session/tenant/resource grants and tool name. Only literal `True` permits execution.
- A durable audit callback. A before-action record must persist successfully before a handler is invoked.

The gateway passes the trusted `ToolExecutionContext` out-of-band. It contains actor ID, session token and request ID. Model-supplied arguments cannot construct or override it. The gateway audit event records actor, request, tool, phase and outcome; it never records the bearer session token or raw tool arguments.

## Example host composition

```python
from core.action_gateway import build_authenticated_action_protocol

protocol = build_authenticated_action_protocol(
    protected_handlers,
    authorize=host_authorize_tool,  # validate current principal, session and grant
    audit=durable_tool_audit,       # append to durable audit storage
)

capability = YourCapability(
    protocol=protocol,
    tools_for_user=schemas_for_authenticated_user,
)
```

Pass that capability through `YukiConversationAPI(tool_capability_for_user=...)`. Keep the schemas and protocol bound together; do not return a schema for a handler absent from this protocol.

## Failure behavior

- Missing or invalid request context: deny without invoking a handler.
- Authorization callback error or non-literal-True result: deny.
- Before-action audit failure: deny without invoking a handler.
- Handler dispatch still passes through `GuardedToolRuntime` bounds and context checks.
- If the after-action audit write fails, the action may already have occurred. The gateway reports that operator reconciliation is required; it does not claim to roll back an external side effect. The durable before-action record remains as evidence of an in-flight/uncertain action.

## Important integration limits

This is an enforceable building block, not proof that every Yuki execution surface already uses it. The shared local chat runtime remains deny-all by default, and the host must deliberately compose protected handlers and callbacks. Do not pass local process-only identity into a hosted API. Do not use this gateway as a substitute for per-resource authorization, workspace ownership checks, network egress policy, sandbox isolation, quotas or approval policy.

External skills, arbitrary plugin imports, shell/code execution and unattended scheduled work remain disabled unless their own trust, approval, isolation and audit requirements are independently satisfied.

## Tests

`tests/test_action_gateway.py` covers context enforcement, actor authorization, pre-action audit failure, structured-protocol compatibility, legacy-handler rejection and uncertain completion when final audit persistence fails. These tests are committed but require CI execution before release approval.
