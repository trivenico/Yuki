# First personal Yuki session (Windows and local CLI)

**Status:** practical developer-preview instructions for the existing persistent CLI. This is not a production release checklist and does not imply that desktop, voice, autonomous tools, or the 100-agent roadmap are complete.

The first target is deliberately small: one owner on one trusted Windows PC, a configured model provider, persistent text conversations, and no implicit tool execution.

## What this path currently provides

- `yuki doctor`: read-only runtime and optional-capability diagnostics.
- `yuki setup`: select OpenAI, Ollama, or Gemini CLI and save non-secret provider preferences.
- `yuki provider-status`: report the configured provider's readiness scope.
- `yuki provider-test`: send a fixed, non-sensitive probe after you explicitly run the command.
- `yuki chat`: persistent local conversations backed by the shared conversation service.
- `/new`, `/list`, `/use ID`, and `/history` inside chat.

**Important boundary:** this CLI chat currently supplies an empty tool registry. The model can answer conversational prompts, but it cannot execute Yuki skills, operate your PC, or dispatch specialist agents from this chat. That is intentional until the shared approval and execution path is release-verified.

## 1. Prepare Windows

Install a supported Python version (3.10 or newer) and Git from their official sources. Open PowerShell in the Yuki repository directory.

Create a virtual environment and install the project in editable mode:

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -e .
```

If PowerShell blocks virtual-environment activation, use the Python executable directly instead:

```powershell
.\.venv\Scripts\python.exe -m pip install -e .
.\.venv\Scripts\python.exe -m yuki_cli doctor
```

The core package installs only its minimal dependencies. Optional voice, desktop, database, and training dependencies are not required for this first text session.

## 2. Check the machine

```powershell
yuki doctor
```

This is a diagnostic report, not a guarantee that a model is installed or reachable. Resolve Python/package errors before proceeding.

## 3. Choose one model provider

Run:

```powershell
yuki setup
```

Choose one of the supported options.

### Option A — local Ollama

1. Install Ollama from its official Windows distribution.
2. Start Ollama and download a model compatible with your PC's RAM/VRAM using Ollama's own model workflow.
3. Run `yuki setup`, choose `ollama`, and enter the exact model name installed locally.
4. Keep Ollama bound to loopback (`127.0.0.1`); do not expose its unauthenticated API to the internet or a public network.

Yuki does not silently send local prompts to a cloud provider. A missing local model should produce an unavailable/error state, not an automatic cloud fallback.

### Option B — OpenAI API

1. Run `yuki setup`, choose `openai`, and select the model you intend to use.
2. Provide `OPENAI_API_KEY` to the Yuki process through your trusted OS secret-management workflow.
3. Do not put API keys in `config.yaml`, source files, screenshots, project messages, or shell history.

API usage may incur charges under your provider account. Yuki's setup command does not collect or store the secret.

### Option C — Gemini CLI

Choose `gemini` in `yuki setup` only if the Gemini CLI is already installed and authenticated for the same Windows user. Yuki's executable-presence check does not prove that the CLI session is authenticated; the live provider test is still required.

## 4. Verify connectivity explicitly

```powershell
yuki provider-status
```

Then, when you are ready to send a fixed probe to the selected provider:

```powershell
yuki provider-test
```

A successful status check alone may mean only that credentials or an executable are present. Treat only `connection_verified` from the live provider test as evidence that the provider answered the probe.

## 5. Start your first persistent conversation

```powershell
yuki chat
```

Try a normal text prompt. Use:

- `/new` to start a separate conversation.
- `/list` to list saved conversations.
- `/use ID` to switch to a saved conversation.
- `/history` to view the current conversation.
- `/quit` to exit.

Conversation records are stored in Yuki's configured local workspace. Keep that workspace on a private, access-controlled drive and back it up. Do not use a shared or public Windows account for personal Yuki data.

## What is not part of this first session

- Desktop sign-in and desktop packaging.
- Voice input, text-to-speech, and wake-word listening.
- Model-directed tool execution, PC control, or autonomous code changes.
- Specialist-agent delegation from the CLI chat.
- Oracle Cloud deployment or multi-device synchronization.
- LoRA/QLoRA training or automatic model updates.

The command `yuki auth bootstrap-admin` creates the single-owner account used by the desktop authentication flow; it is not required to start the local CLI chat.

## If something fails

- **`yuki` is not recognized:** reactivate `.venv` or run `.\.venv\Scripts\python.exe -m yuki_cli ...`.
- **Provider unavailable:** rerun `yuki setup`, inspect `yuki provider-status`, and check the provider's own service/authentication state.
- **Ollama model missing:** verify the exact installed model name and local Ollama service.
- **Provider test fails:** inspect the provider setup and connectivity without sharing API keys or raw secret-bearing logs.
- **Chat storage fails:** check that the configured workspace exists and is writable; preserve a backup before attempting any manual database repair.

## Release verification still required

This guide describes the existing code path. Before calling it a supported personal MVP, the team still needs to pass the current release commit's CI, clean Windows installation and first-run acceptance, real local/cloud provider tests on the target machine, persistent conversation recovery, backup/restore, and security review. See [release readiness](RELEASE_READINESS.md).
