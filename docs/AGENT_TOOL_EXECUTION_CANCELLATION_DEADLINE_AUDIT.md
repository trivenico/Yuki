# Agent Tool Execution: Cancellation and Deadline Propagation Audit

## Finding

**Severity: Medium — cancellation and the agent duration budget cannot interrupt a synchronous tool handler.**

The agent loop implements cooperative cancellation between model turns and between calls in a structured tool batch. However, the cancellation signal and remaining duration budget are not propagated into the guarded runtime or the tool handler itself. Once a handler starts, the agent loop cannot regain control until that handler returns.

This means the configured `max_duration_seconds` is a stop-check budget, not a hard execution deadline for tools.

## Evidence at PR #1346 head `0d6dcd7c4e00ec9d2fae13998ff8e962d34e93df`

### 1. Agent loop checks only around synchronous operations

`core/agent_execution_loop.py` checks `_stop_reason()` before model turns, between streamed provider events, after provider return, and before dispatch. It calls:

```python
results = self.tool_protocol.dispatch(
    encoded_envelope, cancellation_requested=cancel_check
)
```

The loop cannot evaluate its cancellation callback while this synchronous call is blocked.

### 2. Structured protocol checks between calls only

`core/structured_tool_protocol.py` checks `cancellation_requested()` at the start of each batch iteration, then invokes:

```python
output = self._runtime.invoke(call.name, argument)
```

There is no cancellation or deadline argument passed to the runtime.

### 3. Guarded runtime invokes arbitrary synchronous handlers directly

`core/guarded_tool_runtime.py` validates identity and policy, revalidates identity immediately before execution, then calls:

```python
result = str(handler(argument))
```

The handler contract accepts only the serialized argument. It has no standard cancellation/deadline context and no active-operation handle. If a handler blocks on a network request, subprocess, filesystem operation, or another dependency, the agent loop cannot interrupt it.

The runtime catches handler exceptions and reports `outcome_unknown`, which is conservative for side effects, but this does not solve an operation that never returns.

### 4. MCP calls have the same synchronous limitation

`core/mcp_client.py` exposes synchronous `call_tool()` without a cancellation token. Its per-client state lock is held across approval, audit callbacks, token acquisition, and the full HTTP RPC. The transport closes the connection in `finally`, but there is no public active-request cancellation handle.

## Impact and boundaries

- An agent run can exceed `max_duration_seconds` while a tool handler remains blocked.
- A caller can request cancellation, but the currently running handler continues until it returns or its own dependency timeout fires.
- Worker/thread capacity can be consumed by stuck handlers.
- If the handler has already caused a remote side effect, local cancellation cannot prove rollback. The existing `outcome_unknown` treatment for ambiguous handler failures is appropriate and must be preserved.
- This finding does not bypass the local identity, policy, approval, or MCP allowlist checks.

## Recommended remediation

1. Define a standard immutable `ToolExecutionContext` carrying an absolute monotonic deadline, cancellation event/token, invocation ID, owner/session context, and a safe progress/outcome reporter.
2. Preserve compatibility with existing handlers while adding an explicitly registered context-aware handler interface. Do not infer context support by catching `TypeError` from handler execution; that could execute a side effect twice.
3. Pass the context from `AgentExecutionLoop` through `StructuredToolProtocol` and `GuardedToolRuntime` to handlers.
4. Require network/subprocess adapters to use bounded operations and observe cancellation. For non-cooperative handlers, isolate execution in a worker/process that can be terminated safely; do not claim that terminating a worker rolls back remote side effects.
5. Propagate the same absolute deadline into MCP client and pinned transport operations. The transport still needs to include connect/request/header phases, and DNS needs an explicitly bounded resolver contract.
6. Model cancellation by dispatch phase:
   - before handler entry: `cancelled_before_dispatch`;
   - after handler entry but before a definitive result: `outcome_unknown`;
   - after a confirmed result: retain the confirmed outcome, while separately recording that the caller cancelled or stopped waiting.
7. Do not automatically retry a handler after cancellation or timeout unless its operation is explicitly idempotent and reconciliation confirms retry safety.
8. Add deterministic tests with a blocking handler: request cancellation and advance the deadline while the handler is blocked; verify cooperative handlers stop promptly, non-cooperative handlers are explicitly marked still-running/unknown, later batch calls do not start, and no duplicate invocation occurs.

## Verification limits

Reviewed source only:

- `core/agent_execution_loop.py`
- `core/structured_tool_protocol.py`
- `core/guarded_tool_runtime.py`
- `core/mcp_client.py`
- `core/mcp_pinned_transport.py`
- `tests/test_agent_execution_loop.py`
- `tests/test_structured_tool_protocol.py`

No local tests or blocking-handler experiment were run during this pass.
