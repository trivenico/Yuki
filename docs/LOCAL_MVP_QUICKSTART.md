# Local Yuki MVP quick start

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
   - OpenAI: set `OPENAI_API_KEY` in the current user's environment or secret manager.
   - Ollama: start Ollama and install the model selected during setup.
   - Gemini: install and authenticate the supported Gemini CLI.
- Hybrid: install Ollama and its local model. Cloud routing stays off until you explicitly set `YUKI_CLOUD_TASKS`, `YUKI_CLOUD_MODEL`, and the environment variable named by `YUKI_CLOUD_API_KEY_ENV` (default `OPENAI_API_KEY`).

4. Check provider availability, then explicitly verify a live request:

   ```sh
   python main.py provider-status
   python main.py provider-test
   ```

   `provider-test` sends a fixed minimal probe to the configured provider. Run it only when you intend to make that request.

## Start Yuki

- `python main.py` starts the guarded interactive terminal. Inside it, use `/help` to see the commands actually supported by this runtime.
- `python main.py chat` starts persistent local conversation chat.
- In the guarded terminal, `/brain plan GOAL` creates a durable Brain plan and `/brain status PLAN_ID` retrieves it. Plan creation does not approve or execute specialist tasks.
- In the guarded terminal, `/dashboard` opens the optional supervision dashboard when its dependencies are installed; task approval and worker execution remain explicit supervised actions.
- In the guarded terminal, `/skills` lists registered skills and `/task GOAL` starts a bounded model-guided task that requests fresh approval for each skill call.
- In the guarded terminal, `/memory context status`, `/memory context enable`, and `/memory context disable` inspect or change local memory retrieval consent.
- `python main.py web` starts the authenticated local web/API surface.
- `python main.py desktop` starts the optional desktop surface when its dependencies are installed.

The commands above reflect the current canonical CLI and interactive terminal. Do not use undocumented `brain tasks`, `capabilities`, `skills scan`, `skills manifests`, or `agents catalog` subcommands: they are not exposed by the current `yuki_cli.py` parser.

The canonical `main.py` launcher lazily dispatches to the selected surface. Application services stay in modular runtime/composition modules rather than being imported eagerly into the launcher.

## Enable approved specialists for local Brain execution

The local Brain worker and authenticated web governance panel share the same manifest catalog and activation database. A specialist must be explicitly approved and activated before the local worker will invoke its provider-backed handler.

1. Create the first local administrator account:

   ```sh
   python main.py auth bootstrap-admin
   ```

2. Start the authenticated web interface and sign in as that administrator:

   ```sh
   python main.py web
   ```

3. Open the Specialist Governance panel. Select each built-in specialist needed by your plan, submit version `1.0.0`, approve its pending manifest, check its activation state, then explicitly activate it. Submission alone does not approve or activate a specialist.

4. Return to the guarded terminal with `python main.py` and create a Brain plan using `/brain plan Research the topic and prepare a concise report`. Use the optional `/dashboard` surface to inspect and supervise durable tasks where supported by the installed dashboard version. Do not assume that task listing, approval, or worker-cycle commands are available as standalone `main.py brain tasks ...` subcommands. If a required specialist is inactive or revoked, the worker fails closed with `agent_activation_required`; activate that exact profile in the governance panel before retrying. Task approval and specialist activation are separate controls.

The web application currently provides the governance/control plane; it does not start background workers or execute hosted multi-user tasks. The local Brain CLI is the explicit single-operator execution path.

## Memory and safety

- Conversation tool execution is disabled by default in the local chat runtime.
- Saved memory retrieval is off until explicitly enabled. In persistent chat, use `/memory context status`, then `/memory context enable` and confirm the prompt. Use `/memory context disable` to turn retrieval off again. Existing notes are not deleted by disabling retrieval.
- Specialist plans are persisted and supervised. Creating a plan does not mean its work has been approved or executed.
- Optional voice, email, security-lab, firewall, sandbox, and plugin features remain separately configured and permission-gated. Do not enable them just to complete initial setup.

## Local data

Yuki stores its workspace and local runtime data outside the source files according to the configured portable data/config paths. Keep that data directory private, back it up, and never commit credentials, memory databases, tokens, or generated personal data.

## Current limitations

This is a practical development MVP, not a production release. Provider credentials and model availability are machine-specific. Optional desktop/voice/security capabilities require additional installation and validation. Review the repository's release-readiness documentation and CI results before relying on Yuki for sensitive or unattended work.


## Canonical launch commands

Use the lightweight root launcher for every supported entry surface:

- `python main.py` — guarded interactive terminal and local Brain. No specialist task runs automatically; explicit planning, approval and supervised execution remain separate actions.
- `python main.py web` — authenticated local web workspace. The canonical web bootstrap composes provider selection, auth, hosted specialist governance, manifest activation, health, audit and the durable event inbox. It binds to loopback by default; public binding requires explicit opt-in behind a trusted TLS reverse proxy.
- `python main.py desktop` — native desktop application.
- `python main.py doctor` — read-only readiness report.

`main.py` remains a lightweight dispatcher: it does not import optional API, desktop, voice or worker dependencies until the selected runtime is invoked. The actual composition lives in the dedicated application-runtime factories and `api.launcher`, not in a monolithic launcher module.

The hosted control plane currently does not auto-start worker processes. POSIX worker fleet startup is an explicit host bootstrap step and requires the configured process adapter, readiness checks and operator review. The local Brain worker path is separately activation-gated and only runs when the local operator explicitly advances supervised tasks.
