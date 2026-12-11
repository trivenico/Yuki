# Phase 151 — Streaming conversation responses

## HTTP contract

Authenticated clients may submit a turn to:

`POST /v1/conversations/{conversation_id}/messages/stream`

The request body is identical to the ordinary message endpoint:

```json
{
  "content": "Hello Yuki",
  "request_id": "client-generated-id",
  "expected_version": 0
}
```

The response uses Server-Sent Events (SSE), with `text/event-stream` content type:

- `event: delta` — JSON data containing a validated, persisted-answer text fragment.
- `event: completed` — JSON data containing the persisted conversation result, verification provenance and new version.
- `event: cancelled` — JSON data containing the persisted cancelled-turn result.
- `event: error` — generic error code; never provider internals or credentials.

The regular non-streaming endpoint remains supported.

## Provider adapter contract

`AgentExecutionLoop` accepts an optional `stream_model` callable. It yields mappings:

- `{"type": "text_delta", "text": "..."}`
- `{"type": "response", "response": {"text": "...", "tool_calls": {"tool_calls": [...]}}}`

Text fragments are bounded and validated. A final response event carries structured tool calls through the existing parser and guarded tool runtime. Streaming never creates a second tool execution path. If no stream adapter is configured, the service returns a completed SSE event with the final answer; no incremental deltas are claimed.

## Persistence and execution

The authenticated ASGI route runs synchronous generation in a worker thread so it does not block the event loop. The conversation service persists the user turn before model execution and persists the assistant result, including verification provenance, before emitting answer deltas or the completed event. Existing generation leases, owner scoping, request idempotency and version checks remain in force.

## Cancellation and reliability

Client disconnect and explicit authenticated cancellation are implemented. See [Phase 155 — Conversation generation cancellation](PHASE155_GENERATION_CANCELLATION.md) for owner-scoped cancellation, bounded-queue backpressure, agent-loop cancellation checks, provider stream closure, and the remaining synchronous-read timeout limitation.

## Deployment requirements and limitations

- Provider-specific streaming adapters must be implemented and configured for each supported model vendor.
- Provider-native streaming is available for OpenAI-compatible endpoints and Ollama. Anthropic Messages API streaming requires a separate adapter.
- Configure reverse proxies to disable buffering and enforce idle/read timeouts. The response sets `X-Accel-Buffering: no`.
- Use TLS, origin policy and rate limiting at the deployment boundary.
- Streaming tool-call deltas are not forwarded to the browser. Tool calls remain server-side; only validated final answer text is emitted.
- Cancellation is cooperative. A synchronous provider read may continue until data arrives or its configured timeout expires; this does not guarantee immediate upstream billing termination.
