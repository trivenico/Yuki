# Windows desktop + Oracle Cloud deployment target

## Purpose

This document defines the deployment boundary for the Yuki Windows desktop and an Oracle Cloud hosted control plane. It is an architecture target, not evidence that a public cloud deployment is already hardened or ready to expose.

## Target topology

```text
Windows 11 desktop
  - Yuki native desktop UI
  - local encrypted/private user data
  - optional local Ollama inference (127.0.0.1 only)
  - device-paired remote inference worker (optional)
          |
          | outbound HTTPS; short-lived/revocable device credential
          v
Oracle Cloud
  - TLS reverse proxy / ingress
  - Yuki authenticated API and owner sessions
  - PostgreSQL for shared durable application data
  - durable inference/task queues
  - supervised API and worker processes
  - encrypted backups, restore drills, metrics and alerting
          |
          | explicitly selected provider endpoint
          v
Cloud model provider or separately managed private inference host
```

The desktop must remain useful when the cloud is unavailable for local-only workflows. The desktop must not require public inbound connectivity to the Windows PC. The cloud control plane must not silently take over local inference or upload private workspace data.

## Windows desktop responsibilities

- Run the existing native desktop application and shared Yuki application/service composition.
- Store local conversation/cache data and device credentials under the OS user profile with restrictive ACLs; never in the repository or a committed YAML file.
- Keep local Ollama bound to `127.0.0.1:11434`. Do not expose the unauthenticated Ollama API to the LAN or internet.
- Treat local inference as optional. A user can select a configured cloud provider when local hardware is insufficient, but the selection and data-transfer implications must be explicit.
- Use the existing device pairing flow for remote worker enrollment. Store the returned device token in an OS-protected secret store, support revocation, and never log or display the token after enrollment.
- Make background worker start/stop explicit and supervised. Desktop startup must not silently enable code execution, specialist workers, wake-word listening, or privileged integrations.

## Oracle Cloud responsibilities

- Terminate public TLS at a managed ingress/reverse proxy. Require HTTPS for all non-loopback traffic.
- Run the authenticated API as a non-root service with bounded request bodies, timeouts, concurrency, and rate limits.
- Use PostgreSQL for multi-instance shared durable state. Do not use a local SQLite file as a cross-host shared database.
- Run API and workers as separately supervised services. Workers claim owner-scoped jobs with leases, renew leases, and fence stale completions. Scale worker replicas only after the database/queue coordination model and concurrency limits are load-tested.
- Keep secrets in OCI Vault or another managed secret store; inject them at runtime with least privilege. Do not place API keys, device tokens, database passwords, or signing keys in images, YAML, logs, GitHub Actions output, or user data.
- Restrict network egress to required provider endpoints and internal dependencies. Do not expose Ollama's raw API as a public service.
- Use encrypted object storage for backups and artifacts with retention and lifecycle policies. Verify restores into an isolated environment on a schedule.
- Add structured redacted logs, metrics, traces, health checks, alerting, deployment rollback, dependency scanning, image provenance, and patch management before production exposure.

## Model placement and routing

1. Prefer local Ollama for private, low-cost tasks only when the installed model fits available RAM/VRAM and passes task-specific quality checks.
2. Prefer a cloud provider for tasks that exceed local hardware or quality constraints, only after the user has explicitly selected the provider and understands what data is sent.
3. Route by explicit policy and task classification, not model-name heuristics or silent failover. Never retry a task on a different provider if doing so would transfer private content without a separately authorized policy.
4. Record provider identity, model identifier, policy decision, latency, and outcome as bounded operational metadata. Do not persist prompts or secrets in health telemetry.
5. Model recommendations are advisory. Model activation remains an explicit administrator/user action.

## Hardware profile for the current Windows PC

The reported system has Windows 11 and 15 GB RAM. The GPU description `RTX790` is not specific enough to identify its VRAM or compute capability; confirm the exact model name shown in Windows Device Manager and its dedicated GPU memory before selecting a model.

Until then:
- Do not plan around large models such as Inkling 2 Mini on this PC.
- Start with a small quantized model (roughly 1B–4B class) only after confirming Ollama can load it without exhausting system memory.
- Keep context length modest and close other memory-heavy applications during initial tests.
- Benchmark first-token latency, tokens/second, peak system RAM, peak dedicated/shared GPU memory, and quality on Yuki's real tasks.
- If the GPU has limited VRAM, use the PC as a desktop client and run larger inference on a suitably sized Oracle GPU host or an explicitly selected external provider. Oracle GPU capacity and cost must be chosen from current regional availability and budget, not assumed.

## Existing implementation to reuse

- Native desktop UI: `ui/desktop`.
- Shared local application runtime and provider lifecycle: `core/yuki_application_runtime.py`, `core/provider_application_runtime.py`, `providers/runtime_manager.py`.
- Local Ollama adapter and setup guide: `providers/ollama.py`, `docs/LOCAL_OLLAMA_SETUP.md`.
- Authenticated device pairing and inference jobs: Phase 160 API/runtime implementation and `docs/PHASE160_AUTHENTICATED_DEVICE_INFERENCE_API.md`.
- PostgreSQL conversation persistence and migrations: `core/postgres_conversation_store.py`, `core/postgres_migrations.py`, and `migrations/`.

These components have differing readiness levels. Reuse does not imply that the end-to-end Windows-to-Oracle deployment has passed acceptance testing.

## Production gates before public launch

- [ ] Choose an Oracle Cloud region, tenancy/network layout, compute shapes, PostgreSQL service, and monthly budget.
- [ ] Deploy behind TLS ingress with trusted-host/origin policy and request rate limits.
- [ ] Complete owner authentication, device pairing, token rotation/revocation, and secret-store integration tests.
- [ ] Verify tenant/owner isolation across API, database, jobs, logs, backups, and object storage.
- [ ] Run Windows desktop packaging/install/upgrade/uninstall tests on a clean Windows 11 machine.
- [ ] Run real end-to-end tests: pair desktop, create a job, claim it from a worker, renew lease, cancel/revoke, and reject stale completion.
- [ ] Load-test PostgreSQL transactions, job claiming, worker concurrency, API limits, and recovery after process/host restart.
- [ ] Complete backup/restore drills, observability, incident response, dependency/image scanning, and security review.
- [ ] Pass all required CI checks on the exact release commit.

## Rollout order

1. Stabilize and pass the shared runtime's cross-platform quality gates.
2. Validate the Windows desktop and local Ollama path on the actual target PC.
3. Deploy a private Oracle Cloud staging environment with no public signup and a small allow-listed operator group.
4. Validate device pairing and remote inference end-to-end over HTTPS.
5. Complete operational and security acceptance, then consider a controlled production launch.

Until those gates pass, keep the Oracle deployment private and treat Yuki as a restricted developer preview.
