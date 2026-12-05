# Provider Response JSON Recursion Handling Audit

**Severity:** Medium (P2)  
**Area:** Untrusted model-provider response parsing  
**Affected code:** `providers/openai_compatible.py`, `providers/ollama.py`  
**Status:** Remediated on the PR branch; CI pending.

## Finding

Provider responses are external input, even when they arrive from a configured cloud endpoint or a local Ollama service. Response byte limits constrain total payload size but do not constrain JSON nesting depth. A small response can contain deeply nested arrays/objects that exceed Python's JSON decoder recursion limit.

The provider adapters handled malformed JSON syntax and shape errors, but did not consistently catch `RecursionError` from `json.loads`. Such a response could escape the provider's normal error classification and surface as an unexpected server error in the generation path.

OpenAI-compatible tool-call arguments are themselves JSON strings and have a separate parsing boundary, so bounding their character length alone did not prevent excessive nesting.

## Remediation

- Treat `RecursionError` like other malformed provider JSON in OpenAI-compatible non-streaming responses, streamed SSE events, and streamed tool-call argument parsing.
- Apply the same handling to Ollama non-streaming responses and NDJSON stream events.
- Preserve the existing response byte, line, transcript, text, and tool-argument size limits.

Malformed provider data now follows the adapters' existing bounded `RuntimeError` error paths rather than leaking a raw recursion exception.

## Regression coverage

- OpenAI-compatible non-streaming and SSE tool-call arguments with 1,200 nested array levels are rejected as provider errors.
- Ollama response JSON with 1,200 nested array levels is rejected as an unsupported provider response.

## Validation

Regression tests have been added. No local test execution is claimed. GitHub Actions validation for the updated PR head is pending.
