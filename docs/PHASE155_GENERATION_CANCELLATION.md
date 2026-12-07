# Phase 155 — Conversation generation cancellation

## User-facing behavior

An authenticated client can cancel a currently active streaming generation:

```http
POST /v1/conversations/{conversation_id}/messages/cancel
Authorization: Bearer <session-token>
Content-Type: application/json

{"request_id":"the-original-request-id"}
```

The response is `{"cancel_requested": true}` when that exact user's generation is active, otherwise `false`. Conversation ownership is checked before looking up the active request, so guessed IDs cannot cancel another user's work.

## Disconnect handling

The streaming ASGI endpoint watches for `http.disconnect`. A disconnected client sets the same cancellation signal as the explicit cancel endpoint. The active request registry is keyed by authenticated owner, conversation and idempotency request ID, and is removed when the worker finishes. The SSE event queue is bounded; if a slow consumer fills it, the endpoint marks the consumer overloaded, signals generation cancellation, drains stale deltas, and emits a terminal `stream_consumer_too_slow` error. Further provider events are discarded and the worker's terminal sentinel is guaranteed queue capacity. This prevents a slow browser from causing unbounded memory growth or continuing provider work after backpressure has exceeded the supported buffer.

## Agent-loop behavior

`AgentExecutionLoop.run` accepts an optional per-run `cancellation_requested` callback. It checks this callback before model turns, between provider stream events, and before guarded tool dispatch. When cancellation is observed during streaming, the stream iterator is closed when it supports `close()`, no further deltas are forwarded, and the execution returns status `cancelled`.

The conversation service persists a sanitized assistant turn stating that generation was stopped at the user's request. The generation lease is released in the normal `finally` path.

## Provider transport behavior

The agent loop passes its per-run cancellation callback through the provider adapter when the selected streaming implementation declares support for it. The built-in OpenAI-compatible and Ollama streaming adapters check cancellation before opening the request and immediately after each bounded response-line read. On cancellation they return from the generator, closing the response context and preventing further deltas or tool-call accumulation. Providers with older or third-party stream signatures remain compatible and are still stopped by the agent loop between yielded events.

This is cooperative cancellation, not a hard socket abort. If the provider is blocked inside a synchronous network read, cancellation is observed only after that read returns or its configured request timeout expires (currently 1–120 seconds). A disconnect therefore does not guarantee that upstream generation or billing stops instantly. Provider-specific asynchronous abort support remains future work.

## Safety and limitations

- Cancellation is scoped to the authenticated owner, conversation and request ID.
- No user-supplied tool schema or owner identifier is accepted by the cancel endpoint.
- No unguarded tool execution is introduced.
- A provider cancellation callback is optional and never grants tool or data capabilities.
- A disconnected client does not imply that an upstream provider has instantly stopped billing or generation.

## Validation

Tests cover per-run cancellation between stream events, authenticated cancellation, cross-owner isolation, and persistence of the cancelled status. CI must pass on the exact PR head before merge.
