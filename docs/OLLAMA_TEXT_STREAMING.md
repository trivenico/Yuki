# Ollama text generation streaming

`OllamaProvider.stream(prompt)` consumes the local `/api/generate` NDJSON
stream and yields bounded text deltas. It requires an explicit terminal
`done: true` event; malformed or truncated streams fail instead of being
treated as successful generations.

Each event is limited to 64 KiB, the total response to 2 MB, and generated text
to 24,000 characters. Redirects are rejected. Closing the Python generator
closes the response context and underlying HTTP connection, allowing callers
to propagate cancellation to the local transport.

This adapter does not retry or resume generation. Consumers must not persist
partial output as a completed assistant response.
