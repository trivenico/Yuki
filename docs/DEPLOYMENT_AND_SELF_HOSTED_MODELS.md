# Yuki deployment and self-hosted model strategy

## Goal

Yuki must run from one maintained codebase on both a personally controlled Windows/Linux PC and Oracle Cloud Infrastructure (OCI). Local and cloud installations are deployment targets, not separate products. Core conversation, identity, memory, policy, approvals, task state and audit remain Yuki-owned. A model provider never becomes the authority for permissions or side effects.

This document defines the target operating model. It does not claim that OCI deployment, multi-node operation, model fine-tuning or production hardening are already implemented.

## Deployment profiles

### Personal computer (local-first)

- Run the Yuki CLI/desktop application and a local model runtime such as Ollama on loopback.
- Keep SQLite, user memory, approved knowledge, model files and logs under the user's private data directory (for example, the configured `YUKI_HOME`).
- No cloud account or API key is required for a local model workflow once compatible software and model weights are installed.
- Bind local inference to loopback by default. Do not expose Ollama's unauthenticated API directly to a LAN or the public internet.
- Back up Yuki data separately from source code and model caches; encrypt backups and test restores.
- Keep per-machine virtual environments and model runtimes. A Windows virtual environment is not portable to Linux or OCI.

### OCI single-instance deployment

Start with one OCI Compute instance in a private subnet, reachable through a controlled administrative path (for example, a VPN/bastion or tightly restricted ingress). Put TLS termination and authentication in front of any remote Yuki API/UI. Do not expose SQLite files, Ollama ports, PostgreSQL ports or administrative endpoints publicly.

- Use a persistent block volume for application data and model cache; do not treat an instance boot volume as the only copy of user data.
- SQLite is suitable for a single-process/single-instance deployment when its database and WAL files live on supported local persistent storage. Do not share a SQLite database across multiple compute instances or network filesystems as a multi-node database.
- Use PostgreSQL for multi-instance/API deployments. Yuki already has an optional PostgreSQL conversation-store path; validate migrations, pooling, TLS, backup and restore before production use.
- Keep provider credentials in OCI Vault or an equivalent secret manager and inject them at runtime. Never bake secrets into images, user-data scripts, Git, YAML or logs.
- Use least-privilege OCI IAM dynamic groups/policies for instance access to required secrets and storage. Separate development and production compartments/policies.
- Enable encrypted volumes, encrypted backups, patching, audit logging, metrics and alerting. Define retention and deletion rules for conversations, uploaded material and training examples.
- Restrict egress. Explicitly decide which provider endpoints may receive prompts; no silent local-to-cloud fallback.

### OCI model-hosting options

Choose based on actual workload and budget, not assumptions:

1. **CPU instance:** suitable for the Yuki application, API, database client, small quantized models with modest throughput, and orchestration. Expect slower inference for larger models.
2. **GPU-capable compute:** use only when measured latency, context length, concurrency or fine-tuning needs justify GPU capacity. Validate GPU availability, VRAM, driver/runtime compatibility, region quotas and hourly cost before selecting a shape.
3. **Split application and inference:** keep Yuki API/database private and run a separate model-serving process on a private endpoint. Authenticate and encrypt service-to-service traffic; allow only the Yuki workload to call it.

Do not assume a GPU is available in a chosen OCI region or tenancy. Confirm current shape availability and quota in the target tenancy before deployment.

## Shared configuration contract

The current code already supports a useful foundation:

- `YUKI_HOME` and `YUKI_CONFIG` separate user data/configuration from source.
- `provider: ollama` with `ollama_base_url` and `ollama_model` selects a local or explicitly configured HTTPS Ollama endpoint.
- `provider: hybrid` routes to local inference by default and sends only explicitly listed task names in `YUKI_CLOUD_TASKS` to the configured cloud adapter.
- `storage_backend: sqlite` is the default; `storage_backend: postgres` selects the optional PostgreSQL conversation store using a runtime-supplied `database_url`.

These settings are not a complete deployment profile or production secret manager. Before production, add validated environment-specific configuration, health/readiness probes, database migrations, structured redacted logs, operational metrics, backup/restore automation and a deployment smoke test. Keep provider selection explicit and test provider-unavailable behavior.

Example local-only environment (PowerShell):

```powershell
$env:YUKI_HOME = "$HOME\YukiData"
$env:YUKI_PROVIDER = "ollama"
$env:YUKI_OLLAMA_MODEL = "YOUR_INSTALLED_MODEL"
```

Example OCI environment is intentionally not a copy/paste secret-bearing recipe: set the database URL and provider credentials from the secret manager at runtime, select PostgreSQL for multi-instance use, and set an explicit private inference endpoint if a separately hosted Ollama-compatible service is chosen.

## Self-hosted model and training strategy

Yuki should support a controlled lifecycle rather than automatic self-modification:

1. **Use:** select a compatible open-weight model and run it through a supported local adapter (initially Ollama). Record model identifier, quantization, runtime version, context settings and license metadata.
2. **Collect:** save only examples the owner explicitly approves. Support opt-out, deletion, source/provenance tracking and retention. Never silently turn private conversations, credentials, health records, email or workspace files into training data.
3. **Prepare:** validate schema, remove secrets and personal data, deduplicate, check licensing and provenance, and split by conversation/task leakage group so near-duplicates cannot cross train/validation/test.
4. **Fine-tune:** begin with parameter-efficient methods such as LoRA/QLoRA on a compatible model, using hardware-aware batch/context settings. Prefer a local workstation GPU when it has sufficient VRAM; use rented/OCI GPU capacity only when explicitly selected and cost-approved. CPU-only training may be impractically slow.
5. **Evaluate:** compare the base and candidate on the same versioned held-out benchmarks, including task quality, tool-call correctness, refusal/policy adherence, latency, memory use and regression cases. Do not evaluate only on training examples.
6. **Stage:** store candidate weights separately with checksums, license/provenance, training configuration and evaluation report. Require human review and an explicit rollback path.
7. **Promote:** change the active model only through an explicit owner action after evaluation. A fine-tuned model never gains additional tools or permissions.

Training a foundation model from scratch is out of scope for the first practical Yuki release. Fine-tuning an existing open-weight model is the realistic starting point. "Free model" means no per-token API fee for local inference; it does not guarantee zero hardware, electricity, storage, cloud or license costs.

## Security and privacy invariants

- Model output is untrusted input. Only Yuki's guarded runtime authorizes tools.
- Local inference does not mean all Yuki features are offline; web, cloud APIs and remote storage still transfer data.
- Never expose an unauthenticated inference server to the public internet.
- Encrypt data in transit and at rest; scope credentials to one environment and rotate them.
- Keep training data opt-in, minimal, traceable and deletable. Do not upload private data to a hosted training service without a deliberate review and authorization.
- Keep development, evaluation and production datasets and model registries separate.
- No automatic provider fallback, training run, model installation or production promotion.

## Delivery sequence

1. Complete Gate A local MVP: reliable chat, persistence, cancellation/recovery, provider diagnostics, Windows clean install and backup/restore.
2. Add a repeatable local deployment profile and end-to-end Ollama acceptance tests.
3. Add OCI single-instance deployment automation with private networking, secret injection, persistent storage, monitoring and tested restore.
4. Validate PostgreSQL and multi-instance concurrency before scaling the API horizontally.
5. Implement owner-approved training-data export and provenance checks.
6. Add a local LoRA/QLoRA fine-tuning workflow with resource preflight and deterministic evaluation.
7. Add optional OCI GPU training/inference only after cost, quota, privacy and operational reviews.

## Current implementation gaps

- OCI infrastructure-as-code, deployment automation, IAM/Vault integration and operational runbooks are not yet present.
- PostgreSQL support exists in the codebase but must be validated as a deployment path before multi-instance production use.
- The local Ollama adapter exists; end-to-end installation and inference acceptance must pass on the actual target PC.
- Dataset manifests and model evaluation/registry foundations exist, but a complete opt-in collection, local fine-tuning and candidate promotion workflow is not yet delivered.
- No production deployment or training run is claimed by this design document.
