# Yuki Local MVP Quickstart

This guide describes the intended first-run path for the current local MVP. The repository is still under active development; use a clean virtual environment and keep a backup of your workspace.

## 1. Install

Python 3.10 or newer is required.

```bash
python -m venv .venv
# macOS / Linux
source .venv/bin/activate
# Windows PowerShell
# .venv\Scripts\Activate.ps1

python -m pip install --upgrade pip
python -m pip install -e .
```

For the optional browser interface:

```bash
python -m pip install -r requirements-web.txt
```

## 2. First-run diagnostics and provider setup

Run all commands through the canonical `main.py` entrypoint:

```bash
python main.py doctor
python main.py setup
python main.py provider-status
python main.py provider-test
```

The setup flow stores provider selection/preferences, not API secrets. Configure provider credentials using the environment variable documented for that provider. Do not put secrets in `core/default_config.yaml`, commit them, or paste them into issue reports.

A configured API key or installed local model runtime is not proof that generation works. Treat `provider-test` as the connection check.

## 3. Use Yuki chat

```bash
python main.py chat
```

Persistent chat stores conversations in the configured workspace. Chat does not execute local tools. Type `/help` to see chat commands and `/quit` to exit.

## 4. Use Yuki Brain

The Brain CLI commands are being added behind the same canonical entrypoint:

```bash
python main.py brain plan "Research the market for my product"
python main.py brain status PLAN_ID
```

A plan is persisted and routed to specialist task definitions. Planning does not mean the work has been executed. Specialist work remains supervised; approval-required tasks must be approved through the local terminal workflow before a worker can execute them. Supply `--request-id YOUR_STABLE_ID` when retrying the same plan request after a timeout.

## 5. Optional browser interface

Create the first administrator account using the documented local auth setup before exposing the web interface. Set both `YUKI_BOOTSTRAP_ADMIN_USERNAME` and `YUKI_BOOTSTRAP_ADMIN_PASSWORD` for initial bootstrap, then launch:

```bash
python main.py web
```

The server binds to loopback by default. Do not enable public binding unless it is behind a trusted TLS reverse proxy with appropriate network controls.

## 6. Workspace and data

Yuki's workspace defaults to `./yuki_workspace` and can be changed with `YUKI_WORKSPACE`. It contains runtime state such as provider selection, SQLite task/conversation data, and memory-consent state. Back it up securely and do not commit it.

Memory context retrieval is consent-gated. Keep it disabled unless you explicitly want Yuki to retrieve saved personal context. Disabling retrieval does not necessarily erase manually saved notes; use the memory management controls to inspect or delete stored content.

## Current MVP boundaries

- The canonical launcher is `main.py`; it dispatches to modular CLI, terminal, API, and desktop runtimes.
- The Brain planner and durable coordinator are not a general-purpose autonomous software engineer.
- Specialist profiles are bounded task-routing definitions, not 100 always-running model processes.
- Model output is untrusted. Generated code is not automatically executed.
- Tool permissions, approvals, and worker supervision remain explicit.
- Voice, desktop, integrations, cloud routing, and production deployment have optional dependencies and additional setup.
- This project is not production-ready until automated tests, security review, backup/restore, deployment hardening, and operational monitoring gates pass.

See [RELEASE_READINESS.md](RELEASE_READINESS.md) for the current readiness checklist.
