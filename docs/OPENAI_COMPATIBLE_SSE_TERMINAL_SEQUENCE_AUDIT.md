# OpenAI-Compatible SSE Terminal Sequence Validation Audit

Date: 2026-11-29

## Finding

The OpenAI-compatible streaming adapter accepted incomplete Server-Sent Events (SSE) responses as completed model responses. Its previous terminal check rejected a stream only when both the `[DONE]` sentinel and a non-null `finish_reason` were absent. Consequently, either marker alone was sufficient:
- A stream ending with `[DONE]` but no terminal choice `finish_reason` was accepted.
- A stream ending after a choice `finish_reason` but before `[DONE]` was also accepted.

This weakens the provider protocol boundary: truncated or malformed upstream streams could be normalized as complete assistant responses, allowing partial text or tool-call state to proceed into the agent execution pipeline.

## Remediation

`providers/openai_compatible.py` now requires both a non-null terminal `finish_reason` and the SSE `[DONE]` sentinel before emitting the final normalized response. Either missing marker raises a provider error instead of returning a completed response.

Added `test_sse_stream_requires_finish_reason_and_done_sentinel` with regression cases for both incomplete terminal sequences.

## Scope and residual considerations

This change validates the terminal sequence only; it does not attempt to enforce provider-specific finish-reason allowlists, choice-count policy, or every possible SSE framing variation. Those remain separate compatibility and protocol-hardening questions.

## Verification

The regression test was added to the existing provider test module. No local test execution is claimed in this audit. GitHub Actions should provide post-push verification.
