# Generation Lease-Loss During Multi-Call Tool Dispatch Audit

**Finding:** The agent loop checked cancellation/lease loss before dispatching a structured tool-call batch, but `StructuredToolProtocol.dispatch()` then invoked every call in that batch without another check. A lease could expire or cancellation could arrive while an earlier handler was executing, yet later handlers in the same batch would still start.

**Severity:** Medium (P2)  
**Scope:** `core/agent_execution_loop.py`, `core/structured_tool_protocol.py`

## Impact and limits

This creates a bounded window in which a worker that has lost its generation lease, or a user who has cancelled, can start additional tool side effects from the same model-proposed batch. The existing lease heartbeat and final persistence guard prevent a stale worker from committing its assistant response, but they do not retroactively stop a tool batch already in progress.

A handler already entered cannot safely be assumed cancellable or side-effect-free. This fix therefore does not claim to interrupt an active handler or undo completed external actions. It prevents the next handler in the batch from starting after the cancellation/lease-loss signal becomes observable.

## Remediation

- `StructuredToolProtocol.dispatch()` accepts an optional cancellation predicate and checks it immediately before each individual invocation.
- A `ToolDispatchCancelled` signal records how many calls in the batch completed before cancellation.
- `AgentExecutionLoop` passes its existing cancellation predicate (which in the conversation service combines user cancellation and heartbeat lease-loss state) into dispatch.
- The loop returns a cancelled result when the predicate trips between calls. The conversation service's existing explicit lease-loss check still refuses to persist a stale worker's response.
- Added protocol- and agent-loop-level tests where the first handler flips cancellation and the second call must not run.

## Test fixture compatibility repair

While adding the regression coverage, the adjacent tool-protocol and agent-loop test fixtures were found to use the legacy `authorize_tool(name)` policy contract and omit the live identity arguments required by the current `GuardedToolRuntime`. Updated those fixtures to the current `authorize_action(action)` and identity-validation contract. The conversation-service fixture was similarly updated for the current policy interface. This is a test-fixture correction, not a relaxation of runtime authorization.

## Validation

Code and tests are committed to PR #1346. They have not been executed locally in this pass. CI status is checked separately; queued or in-progress checks are not evidence of a pass.
