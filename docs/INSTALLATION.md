# Install and run Yuki

## Requirements

- Python 3.10+ and PyYAML.
- For real AI responses, configure an OpenAI API key in your process environment. The mock provider is test-only and is no longer offered by the runtime provider registry.

## Install from a source checkout

Python 3.10+ is required. The project now declares a stable `yuki` console command:

```sh
python -m pip install .
yuki setup
yuki doctor
yuki provider-status
yuki ask "Hello, Yuki"
yuki chat
```

The first installed invocation creates a non-secret user configuration from the packaged defaults. Configuration is stored in the OS user config directory; runtime data is stored in the OS user data directory. Set `YUKI_CONFIG` or `YUKI_HOME` to override those locations. API keys remain environment variables or OS-managed secrets. `yuki chat` stores conversations in the configured local SQLite workspace and reopens the most recent conversation on the next run. Use `/new`, `/list`, `/use ID`, and `/history` inside chat. The CLI stores a private local owner-scope identifier; it is not a network login credential. CLI tool execution remains disabled, and chat requires a provider that supports Yuki structured agent conversations (currently OpenAI-compatible or Ollama).

For a full source checkout and contributor test environment:

```sh
python -m pip install -r requirements.txt
python -m pip install .
python -m unittest discover -s tests -v
```

The Windows and Linux installer scripts create a virtual environment, install the declared dependencies and project package, then run the test suite. Use `run_yuki_windows.bat` on Windows or `./run_yuki_unix.sh` on Linux to start the installed CLI. macOS is not a supported packaging or release target.

## Guided provider setup

Run `yuki setup` to choose OpenAI, Ollama, or Gemini and save non-secret provider preferences. OpenAI and Ollama ask for a model name; Gemini uses the installed CLI's own model/authentication configuration. Setup never requests or stores API keys. It checks existing YAML for credential-like field names before rewriting it and refuses to modify a configuration containing such fields; move credentials to environment variables or an OS secret manager first.

The setup command writes configuration atomically to the selected user configuration path and applies owner-only permissions on POSIX systems. From a source checkout, setup writes to the OS user configuration directory by default and deliberately refuses to modify repository files. Set `YUKI_CONFIG` only when you want a different configuration path. For OpenAI, set `OPENAI_API_KEY` separately in your shell or secret manager. After setup, run `yuki provider-status`; run `yuki provider-test` only when you consent to sending its fixed probe to the selected provider.

## Verify a real provider request

`yuki provider-status` performs a local readiness check only. To verify that the configured provider can accept a request and return a response, explicitly run:

```sh
yuki provider-test
```

This sends the fixed, non-sensitive prompt `Reply with exactly: YUKI_CONNECTION_OK` to the configured provider. The response text is discarded; Yuki prints only a sanitized success/failure report. A successful check verifies one request at that moment, not future availability, quota, billing status, or every model capability. The request may incur provider charges and sends the probe prompt to the selected provider. Do not run it if you do not consent to that transfer.

## Real AI provider (OpenAI)

Yuki defaults to the OpenAI API using model `gpt-4.1-mini`. Set `OPENAI_API_KEY` in your shell or secret manager before starting Yuki. Do not put the key in `config.yaml`, `.env.example`, source code, or Git. You can override the model with `YUKI_OPENAI_MODEL`; an alternate OpenAI-compatible endpoint requires an explicitly trusted hostname and `YUKI_OPENAI_BASE_URL`. Requests send your prompt to the configured provider. If the key is missing, Yuki reports the provider unavailable rather than fabricating a mock response or silently switching providers. For local inference, set `YUKI_PROVIDER=ollama`, install/run Ollama, and set `YUKI_OLLAMA_MODEL` to an installed model name.

## Windows PowerShell first run

Open PowerShell in the Yuki repository directory. Python 3.10 or newer must be installed and available through the Windows Python launcher (`py`).

Create and activate a project virtual environment, then install Yuki:

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install .
```

If PowerShell blocks activation because of the current execution policy, do not change the machine-wide policy. You can invoke the environment's interpreter directly instead:

```powershell
.\.venv\Scripts\python.exe -m pip install .
.\.venv\Scripts\yuki.exe setup
```

For local inference, install Ollama for Windows from [ollama.com](https://ollama.com/download/windows), open a new PowerShell window after installation, and confirm that the server is running:

```powershell
ollama --version
ollama list
```

If no model is installed, pull one you have chosen and have sufficient memory to run:

```powershell
ollama pull qwen3.5:4b
ollama list
```

Then configure Yuki to use the exact installed model name:

```powershell
yuki setup
# Select: ollama
# Enter the model name shown by: ollama list
yuki doctor
yuki provider-status
```

Run `yuki provider-test` only when you consent to sending its fixed probe prompt to the local provider. Start persistent chat with:

```powershell
yuki chat
```

To use an OpenAI provider instead, choose `openai` in `yuki setup` and set the key only in the current PowerShell process (replace the placeholder locally; never paste a real key into source control or a chat):

```powershell
$env:OPENAI_API_KEY = "YOUR_KEY"
yuki provider-status
yuki chat
```

The environment variable lasts only for that PowerShell process and its child processes. Yuki's CLI chat intentionally starts with no executable tools; provider configuration does not grant local file, shell, or skill permissions.

## Optional integrations

Install only what you intend to use:

```sh
python -m pip install -r requirements-voice.txt
python -m pip install -r requirements-ui.txt
python -m pip install -r requirements-email.txt
```

### Voice

Set `YUKI_VOICE_ENABLED=true` in the process environment. Voice is otherwise disabled. Piper requires a separately installed executable and compatible model file configured with `tts_backend: piper` and `piper_model_path`. Set `YUKI_WAKEWORD_ENABLED=true` and configure `wakeword_model_path` for finite wake-word listening. The app does not create/train a custom model; training requires suitable consented audio data and the detector's training workflow.

Commands: `/voice record SECONDS`, `/voice transcribe AUDIO_PATH`, `/voice speak TEXT`, `/voice wakeword status`, `/voice wakeword listen SECONDS`. Each recording/listening action requires approval. There is no always-on background listener.

### Web skill\n\nThe `web_fetch` skill only fetches HTTPS pages for hostnames explicitly listed under `web_allowed_hosts` in `config.yaml`. An empty allow-list denies all requests. Redirects and private/local IP destinations are blocked.\n\n### Gmail

Install `requirements-email.txt`, configure a Google OAuth client file locally in the workspace, and set `YUKI_GMAIL_ENABLED=true`. OAuth consent may require browser interaction. Gmail access is read-only; sending and changing messages are not implemented. Never commit OAuth tokens or client secrets.

### Dashboard

Install `requirements-ui.txt` and enter `/dashboard` in the guarded runtime. The dashboard displays status and safe controls; sensitive operations remain in the approval-gated terminal.

### Packet inspection\n\nInstall `requirements-security.txt` only if you intend to use the finite Scapy packet capture. Capture requires local authorization and may require OS privileges. The IDS emits alerts only.\n\n### Security lab and firewall

Security lab and sandbox are disabled by default. Nmap needs an explicit private IP allow-list and approval for every scan. Docker requires a digest-pinned image allow-list and approval. IDS packet capture is finite and only emits alerts. Firewall rules are **dry-run only** in this release because durable expiry and restart recovery are not yet implemented. Metasploit execution is blocked.

## Commands

Use `/help` for the complete list, including `/plan GOAL`, local memory search, knowledge indexing, reminders, voice, authorized recon, sandbox and defensive alerts.

## Readiness limits

There is no live LLM-driven tool loop, autonomous project builder, always-on voice service, validated speaker recognition, automatic firewall blocking, or production security certification. Do not treat this version as a finished production release.
