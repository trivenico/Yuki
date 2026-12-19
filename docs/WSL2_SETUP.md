# WSL2 development and runtime guide

Yuki's shared Python core and CLI are designed to be cross-platform. WSL2 is a supported development target, but this guide does **not** claim that every desktop, audio, filesystem-security, or device integration has passed WSL acceptance testing.

## Recommended environment

- Windows 11 with WSL2 enabled.
- Ubuntu 22.04 or 24.04 (or another supported Python 3.10+ Linux distribution).
- Python 3.10 or newer, Git, and a virtual environment.
- Keep the checkout and Yuki data under the Linux filesystem (for example, `~/src/Yuki` and `~/.local/share/yuki`) rather than `/mnt/c` for better Linux file semantics and I/O performance.
- Use a separate Windows checkout only if you also need to build and test the native Windows desktop package.

## Install and run the core

From the WSL terminal:

```bash
sudo apt update
sudo apt install -y git python3 python3-venv python3-pip build-essential
mkdir -p ~/src
cd ~/src
git clone https://github.com/trivenico/Yuki.git
cd Yuki
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e ".[test]"
export YUKI_HOME="${YUKI_HOME:-$HOME/.local/share/yuki}"
yuki doctor
yuki provider-status
yuki agents catalog list
```

If the editable install is not desired, the repository's Unix launcher can be used after dependencies are installed:

```bash
./scripts/portable-yuki-unix.sh
```

The launcher intentionally does not install packages or modify the operating system.

## Model providers

- **Cloud providers:** configure credentials through the documented environment-variable or private user configuration mechanisms. Do not put API keys in tracked YAML, shell scripts, or committed `.env` files.
- **Ollama in WSL:** install and run Ollama inside the WSL distribution for the simplest loopback-only setup. Keep its API bound to the local interface; do not expose port 11434 to the LAN or public internet.
- **Ollama on Windows:** cross-OS localhost forwarding depends on the WSL networking mode and host firewall. Validate connectivity from WSL with the provider diagnostics before selecting the provider. Do not solve connectivity by opening Ollama to all interfaces.
- Choose a model that fits available memory and benchmark it on the actual machine. GPU passthrough, CUDA/ROCm support, and VRAM availability depend on the Windows driver, WSL kernel, distribution, and model runtime; they are not guaranteed by this guide.

## Optional components and current limits

| Component | WSL2 guidance |
|---|---|
| Python core, CLI, provider adapters | Primary WSL target; validate with `yuki doctor` and CI |
| Task runtime and specialist workers | Linux execution path; keep approvals and owner scoping enabled |
| PostgreSQL | Can run in WSL or as a separately managed service; use the documented migration and backup procedures |
| Desktop UI | WSLg may display Qt windows, but this is not a substitute for native Windows packaging/acceptance |
| Microphone, speakers, wake word | Audio device routing varies; install optional voice dependencies and perform real device tests |
| Workspace read tools | Linux descriptor-relative protections are platform-dependent; keep workspace reads disabled if secure descriptor access is unavailable |
| Windows-only integrations | Run and test them in native Windows, not by assuming WSL compatibility |

## Verification checklist

Run the relevant checks after installation:

```bash
yuki doctor
python -m pytest
```

For release qualification, CI must pass on Linux and Windows, and the actual WSL distribution must be tested for:
1. clean install and CLI startup;
2. provider connectivity and bounded inference;
3. task persistence, worker shutdown, and restart recovery;
4. workspace path traversal, symlink, and race-condition rejection;
5. PostgreSQL migrations and backup/restore when enabled;
6. optional Qt and audio behavior on the target machine.

A passing Ubuntu GitHub Actions job is useful Linux coverage, but it does not prove WSLg, Windows-host networking, microphone access, or every WSL filesystem configuration.

## Windows and WSL data boundaries

Treat Windows and WSL as separate runtime environments. Do not share a live SQLite database between them through `/mnt/c` or concurrently open the same data directory from both systems. Use separate data roots or a supported network service such as PostgreSQL. Back up data before moving it between environments.

For native Windows installation and Oracle Cloud deployment, see [Windows and Oracle Cloud deployment](WINDOWS_ORACLE_CLOUD_DEPLOYMENT.md). For current release blockers, see [release readiness](RELEASE_READINESS.md).
