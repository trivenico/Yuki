# OCI deployment and self-hosted model strategy

## Scope and current status

Yuki can use one maintained source tree on a trusted Linux PC and an Oracle Cloud Infrastructure (OCI) Compute instance. OCI is a deployment target, not a separate product. Core identity, memory, policy, approvals, task state and audit remain Yuki-owned.

**This is a deployment design and operator runbook, not proof of a production OCI deployment.** The repository currently has no OCI Terraform/Resource Manager stack, Vault/IAM integration, managed deployment workflow, production reverse-proxy profile, or OCI acceptance test. The authenticated web launcher is intentionally loopback-only; do not expose port 8000 or bind the current launcher to a public interface. Remote browser access requires a separately reviewed TLS reverse proxy, trusted-host validation, rate limiting, network policy and deployment-specific acceptance tests. Until those exist, use Yuki locally on the instance through SSH port forwarding for administration.

## Recommended first OCI topology

Start with one OCI Compute instance in a private subnet. Use a controlled administrative path (VPN, bastion, or tightly restricted SSH ingress). Keep the Yuki process and its data private.

- Attach a persistent block volume for Yuki data and model cache. Do not rely on an ephemeral instance disk as the only copy.
- Keep source checkout separate from private data. Set `YUKI_HOME` to a dedicated data directory and back it up independently.
- SQLite is for a single instance and supported local persistent storage. Never share its database/WAL files between instances or place them on an unsupported network filesystem.
- For multi-instance API deployments, use PostgreSQL only after validating migrations, TLS, connection pooling, concurrency, backup and restore.
- Do not expose SQLite, PostgreSQL, Ollama, model-serving or administrative ports to the public internet.
- Encrypt block volumes and backups; enable OCI audit logging, host patching, monitoring and alerting.
- Restrict outbound traffic. Provider selection must be explicit; no silent local-to-cloud fallback.

## Connect the OCI Linux instance to GitHub

Use a dedicated unprivileged Linux account (for example, `yuki`) and a private repository deploy key with **read-only** access if the instance only needs to pull code.

1. Create an SSH deploy key on the OCI instance as the `yuki` account. Keep its private key outside the repository with owner-only permissions.
2. Add the public key to the GitHub repository as a read-only deploy key. Do not use a personal account token or a write-enabled key for routine deployment.
3. Verify GitHub's SSH host key using GitHub's published fingerprints through a trusted channel; do not blindly trust the first connection prompt.
4. Clone the repository into a versioned application directory, for example `/opt/yuki/app`.
5. Create a Python 3.10+ virtual environment for this Linux host and install the project's declared dependencies. Never copy a Windows/macOS virtual environment to OCI.

Example (run as the dedicated deployment account after the key and host verification are configured):

```sh
sudo install -d -o yuki -g yuki /opt/yuki
sudo -u yuki git clone git@github.com:trivenico/Yuki.git /opt/yuki/app
sudo -u yuki python3 -m venv /opt/yuki/venv
sudo -u yuki /opt/yuki/venv/bin/python -m pip install --upgrade pip
sudo -u yuki /opt/yuki/venv/bin/python -m pip install -e /opt/yuki/app
```

The source repository and private runtime data must not share a writable trust boundary. Set `YUKI_HOME` to a separate persistent directory such as `/var/lib/yuki`, owned by the service account and protected by restrictive permissions. Keep credentials in OCI Vault or another approved secret manager and inject them at process start; never store them in Git, `.env` files committed to the repository, cloud-init user data, or shell history.

## How code updates reach OCI

A GitHub push does **not** update a running OCI checkout automatically. Git stores source; the OCI host must fetch a commit and restart the application to load changed code.

### Controlled manual deployment

After a reviewed change lands on `main`, deploy a specific commit from the OCI host:

```sh
sudo -u yuki git -C /opt/yuki/app fetch --prune origin
sudo -u yuki git -C /opt/yuki/app checkout main
sudo -u yuki git -C /opt/yuki/app pull --ff-only origin main
sudo -u yuki /opt/yuki/venv/bin/python -m pip install -e /opt/yuki/app
```

Then restart the service using the service manager configured by the deployment operator and verify its health and logs. The repository does not currently ship a production OCI systemd unit or health-check contract, so do not invent a service name or treat the commands above as a complete deployment.

For rollback, record the deployed commit SHA before updating. Revert to a previously tested commit only after checking database migration compatibility and taking a backup. Code rollback does not automatically roll back database schema or user data.

### Push-triggered deployment (future automation)

A push-triggered deployment can be added with a GitHub Actions workflow that:
- runs the required CI and security gates on the exact commit;
- uses a narrowly scoped deployment SSH key stored as a GitHub Actions secret;
- connects only to the private deployment endpoint through an approved network path;
- deploys an immutable commit SHA, not an unpinned moving branch;
- verifies health before marking the deployment successful;
- retains the previous release for rollback and never overwrites private data.

Do not install a broad-permission self-hosted GitHub Actions runner on the production OCI host merely to obtain automatic updates. Do not use an unauthenticated webhook that runs `git pull` or shell commands. A successful GitHub push is not the same as a successful OCI deployment.

**Real-time clarification:** updates are not instantaneous. Even a push-triggered pipeline has CI, transfer, installation and restart time. Running Yuki processes continue using the code already loaded in memory until they are restarted. A deployment pipeline can make updates automatic after CI, but it cannot make code changes safely hot-reload into a live Python process.

## Model and inference options

Choose by measured latency, context length, concurrency, VRAM and budget:

1. **CPU instance:** suitable for the Yuki application, API orchestration and small quantized models with modest throughput; larger model inference may be slow.
2. **GPU Compute:** consider only after checking the target region's GPU shape availability, tenancy quota, VRAM, drivers, runtime compatibility and cost.
3. **Split application/inference:** keep Yuki's API and data private, with a separate model-serving process on a private network endpoint. Authenticate and encrypt service-to-service traffic.

Do not assume a GPU shape is available in a selected OCI region or tenancy. Verify current shape availability and quotas in the OCI console before provisioning.

The existing local Ollama adapter can target a deliberately configured endpoint. Never expose Ollama's unauthenticated API directly to the LAN or internet. A remote model endpoint is a separate data processor: explicitly decide which prompt/task classes may leave the instance.

## Configuration and storage

The current code recognizes:
- `YUKI_HOME` for user/workspace data root;
- `YUKI_CONFIG` for an explicit configuration file;
- `YUKI_PROVIDER` and provider-specific environment settings for explicit model selection;
- `storage_backend: postgres` for the optional PostgreSQL conversation-store path when supplied with a runtime database URL.

These are configuration foundations, not a complete OCI deployment profile. Validate exact environment-variable behavior against the selected runtime and keep all secrets outside config files and logs. The authenticated web runtime also requires working OS credential-store support for encrypted inference payload keys; confirm this on the target headless Linux service account before relying on web inference.

## Learning and model improvement

Everyday conversations can improve Yuki's usefulness through owner-approved preferences, corrections, retrieval and verified task outcomes without silently retraining foundation-model weights. Store provenance and consent, support deletion and retention, and evaluate changes against a no-feedback baseline.

If fine-tuning is later introduced:
1. Export only explicitly approved examples.
2. Screen secrets and personal data; record provenance and licenses.
3. Deduplicate and split by conversation/task to prevent leakage.
4. Train a candidate model in an isolated offline job (LoRA/QLoRA may be more practical than training from scratch).
5. Compare it with the baseline on versioned held-out quality, safety, tool correctness, latency and resource benchmarks.
6. Require explicit owner approval and retain a tested rollback path before promotion.

A local model avoids per-token API charges, not hardware, electricity, storage, operational or license costs. Fine-tuning and automatic model promotion are not claimed as implemented.

## Production acceptance checklist

- [ ] Private network and SSH/VPN/bastion access verified; no public Yuki/Ollama/database ports.
- [ ] Dedicated OS account, read-only GitHub deploy key and secret-manager injection verified.
- [ ] Persistent volume, restrictive data permissions, encrypted backup and tested restore.
- [ ] Headless credential-store and encrypted inference-key initialization verified for the service account.
- [ ] Provider selection, no-fallback behavior, timeouts, cancellation and provider-unavailable behavior tested.
- [ ] Database migrations, PostgreSQL concurrency (if used), backup and restore tested.
- [ ] Logs are structured and redacted; metrics, alerting and retention configured.
- [ ] Exact-commit CI, deployment health check and rollback exercised.
- [ ] Public reverse proxy remains disabled until trusted-host, TLS, rate-limit, authorization and network controls pass independent review.
- [ ] Owner-consented learning, data deletion and retention verified.

Do not call the OCI installation production-ready until the applicable checks above have been exercised on the actual tenancy and instance.
