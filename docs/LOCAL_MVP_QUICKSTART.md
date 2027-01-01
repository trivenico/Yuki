# Local Yuki MVP quick start

For the recommended authenticated desktop-first path on one personal laptop, see [Laptop-first Yuki setup](LAPTOP_FIRST_RUN.md). The terminal chat entry point still has a shared authenticated-session integration gap tracked in issue #347; use the authenticated desktop client for personal interactive sessions until that is closed.

This guide covers the current Python-based local MVP. It does not describe Yuki as production-ready or claim that optional integrations are already configured.

## Requirements

- Python 3.10 or newer.
- A trusted local machine.
- One supported provider: OpenAI API, local Ollama, or Gemini CLI.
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

# Optional browser/API runtime
python -m pip install -e ".[web]"
```

Use the same virtual-environment Python interpreter for all subsequent commands.

## First run

1. Inspect local runtime and selected-provider setup. This is read-only: it does not contact the model provider or expose credential values.

   ```sh
   python main.py doctor
   ```

   The report distinguishes a configured provider from a verified live connection. A configured API key or installed CLI is not proof that authentication, networking, or inference works.

2. Select a provider and model. This saves non-secret preferences only:

   ```sh
   python main.py setup
   ```

3. Configure credentials outside source control:
   - OpenAI: set `OPENAI_API_KEY` in the current user's environment or secret manager.
   - Ollama: start Ollama and install the model selected during setup.
   - Gemini: install and authenticate the supported Gemini CLI.

4. Check provider availability, then explicitly verify a live request:

   ```sh
   python main.py provider-status
   python main.py provider-test
   ```

   `provider-test` sends a fixed minimal probe to the configured provider. Run it only when you intend to make that request.

## Start Yuki

- `python main.py` starts the guarded integrated terminal.
- `python main.py chat` starts persistent local conversation chat.
- `python main.py brain plan "Review the architecture and propose the next safe implementation steps"` creates a durable, supervised Brain plan.
- `python main.py brain status PLAN_ID` retrieves a saved plan.
- `python main.py brain tasks list --limit 50` lists bounded, authorized task summaries. Planning and listing do not run worker cycles; specialist execution remains separately supervised and approval-bound.
- `python main.py web` starts the authenticated local web/API surface.
  - Create the first account with `python main.py auth bootstrap-admin`; the same private owner database is used by desktop and web sign-in.
  - The web server binds to `127.0.0.1:8000` by default. This launcher is loopback-only; do not expose it directly to a public network.
- `python main.py desktop` starts the optional desktop surface when its dependencies are installed.

The canonical `main.py` launcher lazily dispatches to the selected surface. Application services stay in modular runtime/composition modules rather than being imported eagerly into the launcher.

## Inspect Yuki's intelligence and specialist capabilities

These commands inspect the capabilities already present in the repository; they do not claim AGI/ASI, start 100 autonomous models, or automatically grant execution permissions.

```sh
# Read-only provider/runtime and intelligence foundation status
python main.py intelligence status
python main.py intelligence benchmarks

# List the bounded specialist capability profiles
python main.py agents catalog list

# Inspect the owner-controlled local learning setting
python main.py learning consent status
```

Local learning is opt-in and defaults off. Enabling it requires interactive confirmation. Task feedback can be reconciled explicitly with `python main.py learning reconcile --limit 100`; this is a bounded maintenance operation, not an always-running learner. Conversation content is not silently added to training data and model weights are not updated by this feature.

## Memory and safety

- Conversation tool execution is disabled by default in the local chat runtime.
- Saved memory retrieval is off until explicitly enabled. In persistent chat, use `/memory context status`, then `/memory context enable` and confirm the prompt. Use `/memory context disable` to turn retrieval off again. Existing notes are not deleted by disabling retrieval.
- Specialist plans are persisted and supervised. Creating a plan does not mean its work has been approved or executed.
- Optional voice, email, security-lab, firewall, sandbox, and plugin features remain separately configured and permission-gated. Do not enable them just to complete initial setup.

## Local data

Yuki stores its workspace and local runtime data outside the source files according to the configured portable data/config paths. Keep that data directory private, back it up, and never commit credentials, memory databases, tokens, or generated personal data.

## Current limitations

This is a practical development MVP, not a production release. Provider credentials and model availability are machine-specific. Optional desktop/voice/security capabilities require additional installation and validation. Review the repository's release-readiness documentation and CI results before relying on Yuki for sensitive or unattended work.
