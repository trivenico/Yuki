# Laptop-first Yuki setup

This is the recommended first deployment path: run Yuki on one trusted personal laptop, validate the core workflows locally, and postpone cloud deployment until the laptop acceptance checks pass.

Yuki is still a restricted developer preview. This guide does not certify it as production-ready.

## Supported starting point

- Python 3.10 or newer.
- Windows 10/11 or a supported Linux distribution for the native desktop application.
- A private OS user account and an up-to-date operating system.
- Internet access only for installing dependencies or using a deliberately selected cloud provider. A local Ollama provider can keep model inference on the laptop once its model is installed.

The desktop packaging target is Windows and Linux. macOS is not currently a supported desktop packaging target.

## 1. Get the source and install core dependencies

Clone the repository from GitHub and open a terminal in its root directory.

**Windows**

Run:

```bat
install_windows.bat
```

This creates a project virtual environment, installs core dependencies and the package, and runs the repository test suite. Do not continue if the installer or tests fail.

**Linux**

Run:

```sh
./install_unix.sh
```

This performs the corresponding virtual-environment, dependency and test steps.

If the full test suite is impractical on the first pass, install the core package manually in a virtual environment and record that the full test suite was not run; do not treat installation alone as acceptance.

## 2. Install the desktop client

The core installer does not install optional Qt desktop dependencies. Using the same virtual environment:

**Windows PowerShell**

```powershell
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements-desktop.txt
python -m pip install -e .
```

**Linux**

```sh
. .venv/bin/activate
python -m pip install -r requirements-desktop.txt
python -m pip install -e .
```

A supported operating-system credential store is required. Yuki Desktop deliberately does not fall back to plaintext session-token storage.

## 3. Create your local owner account and sign in

Run:

```sh
python yuki_cli.py auth bootstrap-admin
python main.py desktop
```

Create a strong unique password at the prompt, then sign in through the desktop window. The desktop session token is stored through the operating-system credential store.

Do not expose the local web/API service to the internet. Its default launcher binds to loopback, and public deployment requires a separate security and operations review.

## 4. Choose how Yuki gets model responses

Choose one provider deliberately during setup:

- **Local Ollama:** install Ollama and a model appropriate for your laptop's RAM/VRAM, start the local service, then select Ollama in Yuki's provider setup. Yuki's adapter defaults to loopback and does not silently route local requests to a cloud provider.
- **Cloud provider:** configure its API credential in the process environment or an OS secret manager. Never put credentials in Git, YAML configuration, chat messages or issue comments.
- **Defer:** complete local account and UI checks before configuring inference.

A configured provider is not proof of a working model. Use `python main.py doctor`, `python main.py provider-status` and, only when you intend to send a live probe, `python main.py provider-test`.

## 5. Validate the first laptop session

1. Confirm sign-in and sign-out work.
2. Confirm the desktop can reopen a conversation after restart.
3. Verify provider availability and complete one deliberate test conversation.
4. Inspect the data directory and confirm it is outside source-controlled files.
5. Keep saved-memory retrieval and learning disabled until you explicitly review and enable their consent controls.
6. Leave external skills, arbitrary shell execution, unattended workers, voice capture and cloud exposure disabled unless their separate security and acceptance requirements have been met.
7. Run `python main.py release gate` and review every unverified requirement. A blocked gate is expected at this stage.

## Important current limitation: terminal chat identity

The desktop client uses the local account/session and OS credential-store path. The canonical terminal chat entry point still has an outstanding shared authenticated-host-session integration gap tracked under issue #347. Its local owner-scope identifier is not a login credential. Until that integration is complete, use the authenticated desktop client for your personal interactive session and do not treat terminal chat as a multi-user authenticated surface.

## 6. Back up before experimenting

Close Yuki before making a backup. Back up its private application-data/workspace directory using an encrypted disk or encrypted backup tool. Keep recovery material separate from the laptop. Never upload memory databases, session tokens, API keys, or personal data into public GitHub issues.

## 7. When to consider cloud deployment

Move to cloud only after the laptop path has repeatable evidence for installation, provider operation, authentication, owner isolation, backup/restore, deletion, worker cancellation, sandboxing, and exact-head CI. Cloud deployment adds network exposure, secret management, monitoring, recovery and operational responsibilities; it is not a shortcut around these gates.
