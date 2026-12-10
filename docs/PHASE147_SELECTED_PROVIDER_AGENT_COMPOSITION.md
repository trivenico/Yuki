# Phase 147 — Selected-provider agent composition

## Delivered

- Add `ProviderManager.create_selected_agent_model()` as the application composition seam between configured provider selection and the bounded agent loop.
- Return `ProviderAgentAdapter` only when the selected provider explicitly implements `generate_chat(messages, tools, tool_choice)`.
- Fail closed for text-only integrations (currently Gemini CLI and hybrid routing) instead of flattening transcripts or silently rerouting agent/tool requests.
- Add registry-level tests for OpenAI-compatible and Ollama agent-model construction and for text-only hybrid rejection.
- Correct Ollama malformed-tool-argument error classification and assert the specific failure in its regression test.

## Application wiring

```python
provider_manager = ProviderManager(config, environ=environ)
agent_model = provider_manager.create_selected_agent_model()
agent_loop = AgentExecutionLoop(agent_model, structured_tool_protocol)
result = agent_loop.run(user_text, tools=advertised_tool_schemas)
```

The application still owns construction of the guarded tool protocol and its policy. This method does not grant permissions, check user approval, dispatch tools, or create a task.


## Request-envelope hardening

The provider agent adapter now applies one shared input contract to streaming
and non-streaming requests. It validates message roles and shapes, validates
tool-definition objects as strict finite JSON, caps serialized tool schemas at
64,000 UTF-8 bytes, and creates detached snapshots before passing data to a
provider SDK. Provider-side mutation therefore cannot rewrite the caller's
messages or registered tool definitions. This boundary supplements, rather
than replaces, the agent loop's complete model-request budget validation.

## Provider support matrix

| Provider | Text generation | Structured agent chat |
|---|---:|---:|
| OpenAI-compatible | Yes | Yes |
| Ollama | Yes | Yes |
| Gemini CLI | Yes | Not yet |
| Hybrid | Yes | Not yet |

Hybrid is intentionally rejected for agent execution until task routing can preserve role transcripts and tool-call semantics end-to-end. This avoids unexpected privacy or routing changes.

## Validation

Deterministic tests cover provider manager composition, adapter construction, fail-closed text-only providers, and malformed Ollama tool arguments. CI must pass on the exact PR head before merge.


## Provider response-envelope hardening

The shared adapter now rejects assistant text above 24,000 characters or
invalid UTF-8, validates the exact provider-neutral `tool_calls` envelope
through Yuki's structured tool parser, and enforces `tool_choice` semantics
for both required and prohibited calls. The executive loop retains its own
independent validation before any dispatch; the adapter check is an earlier
defense-in-depth boundary, not an authorization decision.


## Native streaming composition

`ProviderAgentAdapter` exposes whether the selected provider instance has a
native `generate_chat_stream` implementation. `AgentExecutionLoop` now detects
that advertised capability and composes the adapter's normalized stream method
automatically; applications no longer need to wire `stream_model` separately.
An explicit `stream_model` still takes precedence. Providers without native
streaming remain on the non-streaming path, and requesting streaming directly
from such an adapter still fails closed. Cancellation remains cooperative and
provider/network timeouts remain the hard bound for a blocked synchronous read.


## Streaming resource cleanup

The executive loop closes provider stream iterators in a `finally` path, not
only on cooperative cancellation. Invalid event envelopes, consumer callback
failures, provider exceptions, and normal completion all release generator-
backed response streams. Provider socket reads remain bounded by each adapter's
configured request timeout; synchronous cancellation cannot forcibly interrupt
a currently blocked socket read, so late responses are discarded before tool
execution or persistence.


## Deadline-aware provider timeouts

The executive loop passes its remaining execution budget to adapters that
advertise a `timeout_seconds` keyword. `ProviderAgentAdapter` forwards that
budget only to provider implementations that accept it. OpenAI-compatible and
Ollama chat and streaming requests clamp their socket timeout to the smaller
of the provider's configured maximum and the remaining agent deadline. This
bounds blocked reads to the active turn's remaining budget rather than allowing
a provider's full static timeout to overrun the agent's execution window.
