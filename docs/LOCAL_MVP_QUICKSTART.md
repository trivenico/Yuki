# Local Yuki MVP quick start

This guide covers the current Python-based local MVP. It does not describe Yuki as production-ready or claim that optional integrations are already configured.

## Requirements

- Python 3.10 or newer.
- A trusted local machine.
- One supported provider: deterministic offline mode, OpenAI API, local Ollama, Unsloth-compatible local inference, loopback llama.cpp, or Gemini CLI.
- For the core CLI, install the repository's declared dependencies. Voice, desktop UI, and other optional integrations have separate extras and system requirements.

From the repository root:

```sh
python -m venv .venv
# Linux/macOS
source .venv/bin/activate
# Windows PowerShell
# .venv\\Scripts\\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python -m pip install -e .
```

Use the same virtual-environment Python interpreter for all subsequent commands.

## First run

1. Inspect local runtime and selected-provider setup. This is read-only and does not contact the model provider:

   ```sh
   python main.py doctor
   ```

2. Select a provider and model. This saves non-secret preferences only:

   ```sh
   python main.py setup
   ```

3. Configure credentials outside source control:
   - Offline: no model or credentials are needed. Yuki provides deterministic, limited responses and no network inference.
   - OpenAI: set `OPENAI_API_KEY` in the current user's environment or secret manager.
   - Ollama: start Ollama and install the model selected during setup.
   - Unsloth-compatible local inference: run a local OpenAI-compatible model server, choose `unsloth` in setup, provide its served model name, and set `YUKI_LOCAL_OPENAI_API_KEY` in your OS secret manager. The configured endpoint must use a literal loopback IP address.
   - llama.cpp: start a separately managed OpenAI-compatible server on a literal loopback IP, select `llama_cpp`, and provide its served model name. Yuki does not download model weights or start the server. Only plain HTTP on loopback is allowed.\n   - llama.cpp: start a separately managed OpenAI-compatible server on a literal loopback IP, select `llama_cpp`, and provide its served model name. Yuki does not download model weights or start the server. Only plain HTTP on loopback is allowed.\n   - Gemini: install and authenticate the supported Gemini CLI.
   - Hybrid: install Ollama and its local model. Cloud routing stays off until you explicitly set `YUKI_CLOUD_TASKS`, `YUKI_CLOUD_MODEL`, and the environment variable named by `YUKI_CLOUD_API_KEY_ENV` (default `OPENAI_API_KEY`).

4. Check provider availability, then explicitly verify a live request:

   ```sh
   python main.py provider-status
   python main.py provider-test
   ```

   `provider-test` sends a fixed minimal probe to network/model providers. In deterministic offline mode it reports local availability without claiming model inference or a remote connection. Run it only when you intend to make a live provider request.

## Start Yuki

- `python main.py` starts the guarded integrated terminal.
- `python main.py chat` starts persistent local conversation chat.
- `python main.py brain plan "Review the architecture and propose the next safe implementation steps"` creates a durable, supervised Brain plan.
- `python main.py brain status PLAN_ID` retrieves a saved plan.
- `python main.py brain tasks list` shows bounded, redacted durable task summaries; add `--state STATE` or `--limit N` to filter the list.
- `python main.py brain tasks approve TASK_ID --version VERSION` requests explicit confirmation before approving that exact queued task version.
- `python main.py brain tasks run-cycle` requests explicit confirmation, then runs one bounded worker cycle for approved tasks only.
- `python main.py capabilities list` prints the read-only capability manifest and evidence status without starting a provider or executing skills.
- `python main.py skills scan` statically inspects skill candidates with Python AST; it never imports or executes candidate modules.
- `python main.py skills manifests` discovers bounded JSON skill manifests and reports their digest, requested permissions, and pending-review status; it does not import entrypoints or execute skills.
- `python main.py skills approve SKILL_NAME` asks for confirmation and records approval for the current manifest digest in the local workspace database. This approves metadata only; it does not trust, import, register, or execute the skill.
- `python main.py skills approvals list` lists persisted approvals and revocations.
- `python main.py skills approvals audit` compares persisted approvals with current manifests and labels stale, missing, and revoked records without enabling execution.
- `python main.py skills revoke SKILL_NAME --sha256 DIGEST` revokes one exact manifest digest. A changed manifest has a different digest and requires a fresh review.
- `python main.py skills audit` compares skill modules with static imports in the built-in registry; it is a heuristic and does not import or execute skills.
- `python main.py agents catalog list` lists the 100 bounded specialist profiles without starting workers or initializing a provider.
- `python main.py web` starts the authenticated local web/API surface.
- `python main.py desktop` starts the optional desktop surface when its dependencies are installed.

The canonical `main.py` launcher lazily dispatches to the selected surface. Application services stay in modular runtime/composition modules rather than being imported eagerly into the launcher.

## Hosted web/API setup


The hosted web API also requires the inference payload encryption key store to be
initialized once before its first launch. Install the web and crypto dependencies,
then run this as the same OS user that will start Yuki:

```sh
python -m pip install -r requirements-web.txt
python scripts/initialize_inference_keys.py
python main.py web
```

Keep the native OS credential store available across restarts and include it in
the secure backup/recovery plan alongside the workspace database. See
[Inference payload encryption](INFERENCE_PAYLOAD_ENCRYPTION.md).

## Memory and safety

- Conversation tool execution is disabled by default in the local chat runtime.
- Saved memory retrieval is off until explicitly enabled. In persistent chat, use `/memory context status`, then `/memory context enable` and confirm the prompt. Use `/memory context disable` to turn retrieval off again. Existing notes are not deleted by disabling retrieval.
- Specialist plans are persisted and supervised. Creating a plan does not mean its work has been approved or executed.
- Optional voice, email, security-lab, firewall, sandbox, and plugin features remain separately configured and permission-gated. Do not enable them just to complete initial setup.

## Local data

Yuki stores its workspace and local runtime data outside the source files according to the configured portable data/config paths. Keep that data directory private, back it up, and never commit credentials, memory databases, tokens, or generated personal data.

## Current limitations

This is a practical development MVP, not a production release. Provider credentials and model availability are machine-specific. Optional desktop/voice/security capabilities require additional installation and validation. Review the repository's release-readiness documentation and CI results before relying on Yuki for sensitive or unattended work.
