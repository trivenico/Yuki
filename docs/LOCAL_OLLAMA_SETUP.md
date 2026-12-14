# Local Ollama setup for Yuki

Yuki can use a local Ollama server through the existing `OllamaProvider`. Keep Ollama and Yuki on the same PC for the simplest and safest setup.

## 1. Install Ollama

Install the desktop app from https://ollama.com/download for Windows, macOS, or Linux. Start Ollama and confirm that its local API is listening at `http://127.0.0.1:11434`.

## 2. Pull models

Examples:

```sh
ollama pull qwen3:8b
ollama pull llama3.2
ollama pull nomic-embed-text
```

Inkling 2 Mini is available in the Ollama model library:

```sh
ollama pull inkling-2-mini
```

Inkling 2 Mini is a substantially larger model (roughly 19–20 GB of model files). Thinking Machines lists Apple silicon with at least 32 GB unified memory as a supported Ollama configuration. Do not assume it will run well on every Windows/Linux GPU or low-memory PC; check the current model card and available memory first.

## 3. Verify Ollama

```sh
ollama list

# From the Yuki repository, list installed models without changing selection:
yuki ollama-models
ollama run qwen3:8b
```

The local model list API is:

```sh
curl http://127.0.0.1:11434/api/tags
```

On Windows PowerShell, use:

```powershell
Invoke-RestMethod http://127.0.0.1:11434/api/tags
```

## 4. Select one installed model in Yuki

Select Ollama as the active provider if it is not already selected:

```sh
yuki provider-catalog
yuki provider-select ollama --confirm
```

List installed models and select an exact identifier:

```sh
yuki ollama-models
yuki ollama-select-model qwen3:8b --confirm
```

The selection command requires explicit confirmation, checks the live installed-model catalog, and updates only non-secret provider/model preferences. It does not download or load a model; restart Yuki after selection. It also refuses to modify a source-checkout configuration. If you run from a source checkout, set `YUKI_CONFIG` to a private user-owned config path before selecting a model.

Then run:

```sh
yuki doctor
yuki provider-test
yuki ask "Reply with a short local inference test."
```

The current Yuki runtime selects one Ollama model at a time. Per-task multi-model routing remains a separate capability; pulling several models does not make Yuki automatically switch among them.

## 5. Keep the endpoint private

When Yuki and Ollama run on the same PC, keep the endpoint at `127.0.0.1`. Do not expose Ollama's unauthenticated API directly to the public internet. If Yuki runs on another machine, use a private network/VPN and a properly authenticated TLS-protected gateway rather than opening port 11434 to the internet.

## Model and hardware notes

- Model files consume disk space; inference also needs additional RAM/VRAM for runtime state and context.
- Large context windows increase memory consumption.
- Start with a smaller Qwen model to validate the local setup before downloading larger models.
- Image input and tool-calling depend on the chosen model and adapter support. The current Yuki Ollama adapter supports structured tool proposals; Yuki's own authorization layer remains responsible for deciding whether any proposed tool may execute.
