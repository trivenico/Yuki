# In-Flight Model Cancellation Completion Audit

**Finding:** Cancellation could arrive while a non-streaming provider call was in progress, but the agent loop accepted a normal no-tool final answer without checking cancellation again after the provider returned.

**Severity:** Medium (P2)  
**Classification:** User-visible cancellation correctness

## Impact

A user could request cancellation during a blocking model call, then receive and persist the provider's late answer as a completed response. The existing checks covered cancellation before model invocation, during streaming events, and before tool dispatch, but not the provider-return boundary for a non-streaming final answer. The narrow issue did not demonstrate interruption of the provider's already-running synchronous request.

## Fix

- Added a cancellation/deadline check immediately after model or stream response acquisition and before validating or accepting the response.
- Added a service-level cancellation check after the agent loop returns and before persisting the assistant response. This is defense in depth for cancellation arriving between the loop's final check and service result handling.
- A cancellation observed at either boundary produces the explicit stopped response and persists the generation as `cancelled`.

## Regression coverage

- Agent-loop test flips cancellation during the non-streaming model callback and verifies that the returned text is not accepted.
- Conversation-service test verifies that the late provider answer is not persisted and that the explicit stopped response is persisted instead.

## Validation

Changes and tests are committed to PR #1346. Tests have not been executed locally in this pass. CI status is reported separately and must not be interpreted as passing while checks remain queued or in progress.
