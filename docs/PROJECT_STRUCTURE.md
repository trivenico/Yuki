# Yuki repository map

**Scope:** This is a navigation map of the current modular repository, not an exhaustive file manifest. Package roots and entry-point behavior below were checked against `pyproject.toml` and `main.py` on the current mainline. For the exact tracked-file inventory, use the Git tree for the target commit.

## Canonical entry point

`main.py` is the installed `yuki` entry point (`yuki = "main:main"`). It is intentionally a lightweight, lazy dispatcher:

| Command | Runtime |
|---|---|
| `yuki chat` | `core.yuki_application_runtime.run_local_chat` |
| `yuki standby` / `yuki terminal` | `integrated_terminal` |
| `yuki desktop` | `ui.desktop.launch` |
| `yuki web` | `api.launcher` |
| `yuki db-migrate` | `core.postgres_migrations` |
| other CLI commands | `yuki_cli` |

Keep application composition, lifecycle management, provider clients and domain behavior in their owning packages. Do not turn `main.py` into a monolith. New host commands should be added only when a supported, tested host composition exists.

## Current packaged Python domains

The setuptools package discovery configuration currently includes these package roots:

| Package | Responsibility (high-level) |
|---|---|
| `api/` | Authenticated API and web-host integration |
| `automation/` | Task runtime, workflows, specialist coordination and supervised maintenance |
| `companion/` | Companion persona and interaction behavior |
| `core/` | Application/runtime foundations, configuration, identity, storage, authorization and migrations |
| `defense/` | Defensive security analysis and bounded security capabilities |
| `evaluation/` | Evaluation, quality and benchmark infrastructure |
| `hackback/` | Security-lab / response-related capabilities; keep use explicitly authorized and bounded |
| `intelligence/` | Planning, reasoning and intelligence services |
| `knowledge/` | Knowledge and retrieval services |
| `migrations/` | Packaged migration assets |
| `providers/` | Model/provider adapters |
| `skills/` | Skill contracts and built-in capabilities |
| `ui/` | Desktop and web user interfaces |
| `voice/` | Voice input/output integrations |

Other root-level modules are intentionally retained as compatibility or interface entry points (including `integrated_terminal.py` and `yuki_cli.py`). Do not bulk-move them without an import-graph audit, compatibility tests and packaging validation.

## Runtime and storage boundaries

- Keep local-first state and offline workflows available when model providers are unavailable.
- Use SQLite for suitable local state and PostgreSQL for shared concurrent deployments where configured; apply the documented repository contracts, migrations and backup/restore gates.
- Treat vector indexes as derived retrieval structures, not the source of truth for user records.
- Keep documents, model artifacts and generated media in configured data/object storage, outside source control.
- Keep credentials in OS credential stores or an approved secrets manager; never put secrets in tracked configuration.
- Keep owner scope, consent, authorization, audit and deletion policy in authoritative services—not in model prompts or UI-only checks.

See [database and learning architecture](database-and-learning-architecture.md) and [native intelligence architecture](NATIVE_INTELLIGENCE_ARCHITECTURE.md).

## Dependency profiles

The base installation is intentionally small. Optional extras are declared in `pyproject.toml`:

- `device-agent`: OS keyring integration.
- `web`: API server, cryptography and keyring.
- `production-storage`: PostgreSQL driver/pool, cryptography and keyring.
- `voice`: speech recognition, audio I/O and wake-word dependencies.
- `ui`: terminal UI.
- `desktop`: Qt desktop UI, keyring and cryptography.
- `desktop-build`: desktop packaging.
- `email`: Google API and OAuth client libraries.

Install only the profiles needed for the target deployment. CUDA, Triton, JAX, Rust, C++, Mojo/MAX and other accelerators must remain optional, workload-specific additions; do not add them to the CPU-first base install without measured benefit and platform CI.

## Tests, operations and documentation

- `tests/`: unit, integration, security and acceptance coverage. Keep tests aligned with the package/runtime boundaries.
- `scripts/`: diagnostics, packaging and operator workflows.
- `.github/workflows/`: CI, quality gates and supported-platform validation.
- `docs/`: architecture decisions, setup, security, deployment, capability audits and release gates.
- Runtime databases, private memory, logs, model downloads and generated artifacts belong in user data directories and must not be committed.

## Integration and release rules

1. Make each change in the package that owns the behavior; connect it through the shared application/runtime contract.
2. Keep `main.py` a stable dispatcher and preserve lazy imports for optional dependencies.
3. Require owner-scoped authorization, explicit consent and auditable approval for side effects.
4. Treat imported skills, retrieved documents and model outputs as untrusted input.
5. Require isolated execution for untrusted code; a host subprocess is not a sandbox.
6. Validate Linux and Windows behavior, clean installation, migrations, backup/restore and rollback before release.
7. Merge legacy branches only after comparing against current `main`, reconciling conflicts and dependencies, and obtaining passing checks on the exact candidate head.
8. A package, role catalog, roadmap entry or model adapter is not evidence that an end-to-end capability is production-ready.

## Current readiness

Yuki is still a restricted developer preview. See [release readiness](RELEASE_READINESS.md) for explicit acceptance gates. Native planning, memory, learning, specialist coordination and optional model adapters are engineering capabilities; they do not establish achieved AGI or ASI. Improve them through measurable evaluations, provenance, consent, resource limits and human-approved evolution.
