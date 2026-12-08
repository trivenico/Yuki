# Configure a real Yuki model provider

Yuki defaults to the OpenAI-compatible provider, but it does not include credentials. A provider is not considered working until the live smoke test succeeds on the target machine.

## OpenAI-compatible cloud provider

Set `OPENAI_API_KEY` in the environment of the process that launches Yuki. Never put the key in `config.yaml`, source files, shell scripts, issue reports, or chat transcripts.

PowerShell (current terminal only):

```powershell
$env:OPENAI_API_KEY = "YOUR_KEY"
$env:YUKI_PROVIDER = "openai"
$env:YUKI_OPENAI_MODEL = "gpt-4.1-mini"
python -m tools.provider_smoke_test --confirm-live-request --json
```

macOS/Linux (current shell only):

```sh
export OPENAI_API_KEY='YOUR_KEY'
export YUKI_PROVIDER=openai
export YUKI_OPENAI_MODEL=gpt-4.1-mini
python -m tools.provider_smoke_test --confirm-live-request --json
```

The smoke test sends one short prompt. Its report omits response content and exception details. Provider usage charges may apply.

## Local Ollama provider

Install and start Ollama separately, download a model appropriate for the host, then configure its exact installed model name:

```sh
export YUKI_PROVIDER=ollama
export YUKI_OLLAMA_MODEL='your-installed-model'
python -m tools.provider_smoke_test --confirm-live-request --json
```

On PowerShell use `$env:NAME = "value"` instead of `export NAME=value`. Yuki expects Ollama at loopback `http://127.0.0.1:11434` by default. Yuki does not silently download models.

## Gemini CLI provider

Install and authenticate Gemini CLI using its own documented setup, then run:

```sh
export YUKI_PROVIDER=gemini
python -m tools.provider_smoke_test --confirm-live-request --json
```

The provider is unavailable if the CLI is not installed or authenticated. Yuki does not perform login or alter CLI credentials.

## Native streaming acceptance

After non-streaming succeeds, test streaming separately:

```sh
python -m tools.provider_smoke_test --confirm-live-request --stream --json
```

A provider without Yuki's native chat-stream contract fails this check. A successful non-streaming test does not prove streaming, desktop cancellation, or wake-word behavior.

## Timeouts and hybrid routing

- `YUKI_PROVIDER_TIMEOUT_SECONDS`: request timeout, 1–120 seconds (default 45).
- `YUKI_OPENAI_MODEL`: OpenAI-compatible model override.
- `YUKI_OPENAI_BASE_URL`: OpenAI-compatible API base URL override.
- `YUKI_OLLAMA_MODEL`: local Ollama model override.
- `YUKI_CLOUD_MODEL`, `YUKI_CLOUD_BASE_URL`, `YUKI_CLOUD_API_KEY_ENV`: optional cloud adapter settings for hybrid mode.
- `YUKI_CLOUD_TASKS`: comma-separated task names explicitly eligible for cloud routing.

Hybrid mode routes only explicitly allow-listed task names to a configured cloud adapter. Review the data-sharing implications before enabling it. There is no implicit provider fallback.

## Troubleshooting and safety

- Check the selected provider, model name, local service/CLI, and credential environment in the same terminal used to launch Yuki.
- Never paste an API key into a bug report. Revoke any exposed key with its provider.
- Prefer dedicated, least-privilege keys and provider-side usage limits.
- The smoke test is opt-in because it sends a real request. It is not a substitute for full conversation, streaming, cancellation, desktop, or clean-install acceptance.
- Credentials are currently read from environment variables or the provider CLI's own authentication mechanism. Do not assume Yuki has integrated OS-keychain storage; that capability is not yet verified.
