# OpenAI-Compatible SSE Terminal Protocol Audit

**Date:** 2026-11-29  
**Scope:** `providers/openai_compatible.py` — `generate_chat_stream`  
**Disposition:** Fixed on the PR branch; CI verification pending.

## Finding

The streaming adapter accepted a provider response as complete when it saw `[DONE]` without a preceding choice `finish_reason`. It also accepted arbitrary terminal-reason values and did not prevent further SSE data events after a terminal choice event. A malformed or truncated provider stream could therefore be normalized as a successful completion, or contradictory trailing events could alter the interpretation of an already completed response.

The agent execution loop treats the final provider response as the model turn to validate and potentially dispatch through the guarded tool protocol. Clear terminal framing is therefore required before a stream can be accepted as a completed turn.

## Remediation

- Require both a supported choice terminal reason and the SSE `[DONE]` sentinel.
- Accept only the recognized Chat Completions finish reasons: `stop`, `length`, `tool_calls`, `content_filter`, and legacy `function_call`.
- Reject non-string, unknown, or repeated finish reasons.
- Reject any subsequent data event after a finish reason has been received.
- Preserve the existing bounded response size, tool-call normalization, and guarded tool-dispatch boundary.

## Regression coverage

Added tests for:
- `[DONE]` without a finish reason.
- Non-string and unsupported finish reasons.
- Content arriving after the terminal finish reason.
- Conflicting repeated finish reasons.

Existing valid stop and tool-call SSE fixtures remain unchanged.

## Verification

The changes were committed to PR #1346. No local test execution is claimed. GitHub Actions status must be checked on the resulting PR head; pending or queued workflows are not treated as passing.

## Residual considerations

The adapter continues to consume the first choice from each event, consistent with the single-completion request shape used by this integration. Supporting multi-choice streaming would require an explicit choice-index contract throughout the adapter and agent loop rather than silently mixing choices.
