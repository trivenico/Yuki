# Phase 55 — Provider smoke-test operational gate

## Purpose
The live smoke test is the operator-controlled boundary between unit-test confidence and a real model round trip. CI must never send prompts to a provider account.

## Before a live test
1. Select an explicit provider in the local configuration or through the supported environment override.
2. For Gemini, install the official Gemini CLI and complete its supported account login as the same OS user running Yuki.
3. Confirm the configured model/provider terms permit sending the smoke-test prompt.
4. Run the command only when you consent to transmitting one short prompt.

## Run
```bash
python -m tools.provider_smoke_test --confirm-live-request --json

# Explicitly test native streaming on providers that support it
python -m tools.provider_smoke_test --confirm-live-request --stream --json
```

Without `--confirm-live-request`, the command exits before loading the provider or making a network request. The report includes provider name, pass/fail, elapsed time, response character count, streaming mode, and a sanitized detail; it does not include model output or raw exception text.

The default command tests one non-streaming generation. The `--stream` command requires native `generate_chat_stream` support, sends a single user message with no tools, and requires a valid final response event with non-empty text. It fails rather than silently falling back to non-streaming inference.

## Interpreting results
- `pass`: the configured provider reported available and returned non-empty text in the selected mode. A streaming pass verifies one native stream and final response event; it does not verify mid-stream cancellation against a live provider, model quality, tool execution, long-running stability, quota headroom, or production readiness.
- `fail`: the provider is unavailable, is mock, returned no usable text, or raised an error. Inspect provider-local logs without copying secrets into issue trackers.
- For Gemini, executable availability alone does not prove account authentication; the actual generation call is the authentication/quota check.

## CI
CI uses fake providers only. No API keys, browser login sessions, or real inference calls are required for unit tests.
