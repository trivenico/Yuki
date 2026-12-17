# Yuki Cloud + Windows Companion Architecture

**Status:** target architecture and implementation contract, 16 December 2026  
**Release targets:** Oracle Linux 9 on Oracle Cloud Infrastructure (OCI), plus Windows 11 x64 desktop. macOS is optional and is not a Gate A dependency.

## Product contract

Yuki is one logical assistant with one owner identity and a shared cloud-backed conversation/task experience. The OCI deployment is the continuously available control plane. Each Windows PC or laptop is a separately enrolled execution device and user interface. A device may be offline without taking the cloud service offline.

This is not two independent Yuki installations that synchronize entire databases. The cloud owns canonical account identity, conversation history, durable task state, approvals, schedules, audit records and policy-governed memory. A Windows device owns its local device key, local workspace permissions, local application integrations, local model configuration and any explicitly local-only data. The user can choose whether a given conversation or memory item is eligible for cloud storage.

## Target topology

```text
                 HTTPS / WSS (outbound from device)
+-------------------------------+       +----------------------------------+
| Windows 11 PC / laptop        |       | OCI: Oracle Linux 9              |
|                               |       |                                  |
| Yuki Desktop UI               |<----->| Authenticated Yuki API            |
| Yuki Device Agent             |       | Identity / sessions / policy     |
| - device key in OS key store  |       | Canonical conversations          |
| - outbound reconnect loop     |       | Durable task queue + approvals   |
| - explicit capability grants |       | Memory / learning / audit        |
| - local file/app adapters     |       | Scheduler + supervised workers   |
| - optional local inference    |       | Provider/model routing            |
| - local task executor         |       | Device registry + task router     |
+-------------------------------+       +----------------------------------+
             |                                      |
             v                                      v
      Local resources                         Cloud resources
      (user-authorized only)                  (owner-scoped)
```

The Windows agent initiates the connection outbound. Do not require an inbound listener, port-forwarding, or public exposure of a PC. Use HTTPS for request/response APIs and an authenticated WebSocket or long-poll transport for device presence and task notifications. Reconnect with bounded exponential backoff and jitter; use a durable cloud queue so a disconnected device does not lose work.

## Current command-line entry point

The canonical launcher now exposes the existing outbound heartbeat client through:

```powershell
$env:YUKI_DEVICE_ENDPOINT = "https://your-yuki-host.example"
$env:YUKI_DEVICE_TOKEN = "<short-lived-or-revocable-device-credential>"
python main.py device-agent --once
python main.py device-agent --interval 30
```

Use the Windows OS credential store for a durable installation; environment variables above are a development/operator example, not a recommended long-term secret store. The client sends bounded hardware metadata over HTTPS, persists a replay-resistant sequence counter, and supports a one-shot smoke check or a foreground heartbeat loop. It does **not** yet claim or execute general desktop tasks, stream conversation events, or install itself as a Windows service. Do not expose the token in shell history, logs, screenshots, or support bundles. Stop the foreground loop with Ctrl+C; server-side device revocation remains the authority for disabling credentials.

## Responsibilities

### OCI cloud control plane

- Run the authenticated API behind a trusted TLS reverse proxy; bind the application server to loopback/private interfaces.
- Keep the canonical task queue, approvals, device registry, audit trail and cloud-authorized conversation state.
- Run only explicitly activated cloud workers under a dedicated non-root service account with resource limits and least privilege.
- Keep durable storage outside the source checkout. Use encrypted secrets, tested backup/restore, retention and account-erasure workflows.
- Route a task to cloud only when the task policy and required capabilities permit it. Cloud workers never receive a Windows filesystem path or Windows credential.
- Continue cloud-safe schedules and tasks when every Windows device is offline.

### Windows desktop and device agent

- Provide a desktop UI for the same owner account, showing cloud conversation/task state and device connectivity.
- Pair through a short-lived, single-use challenge created by an authenticated cloud session. Store only a revocable device credential securely (Windows Credential Manager/DPAPI-backed OS key store); never store a reusable pairing code.
- Maintain an outbound authenticated connection and heartbeat. Device status must distinguish online, disconnected, revoked and needs-upgrade.
- Advertise a versioned capability manifest (for example, selected workspace read, selected workspace write, approved app integration, local inference). The cloud intersects requested task capabilities with owner grants and device policy; it never trusts a client-supplied permission claim.
- Execute local work only inside user-selected workspace roots and per-capability allowlists. Require explicit confirmation for destructive file changes, shell execution, software installation, credential access, screen capture, microphone/camera use, or external transmission.
- Support pause, revoke, disconnect and local data wipe controls. Revocation must invalidate the device token server-side and stop accepting new work immediately.
- Keep local model execution optional. A local model is not automatically allowed to access cloud data or local files.

## Device task handler registry

The device agent now has a fail-closed, code-defined handler registry contract
in `core/device_task_handlers.py`, documented in
`docs/DEVICE_TASK_HANDLER_REGISTRY.md`. The registry starts empty and requires
an exact task-kind/capability match, a pinned handler version, strict JSON
payload validation and bounded JSON results. It does not dynamically import
task code and is not an OS sandbox. No production handler is currently
registered, and the launcher capability allowlist remains empty. A restricted
Windows executor, execution-time permission checks, filesystem/network
boundaries, OS isolation and end-to-end lease/revocation tests remain mandatory
before device task execution can be enabled.
The selected-workspace path preflight in `core/device_workspace_policy.py` is
only preliminary: it checks symlink/reparse-point ancestors as a preflight, but does not close
filesystem TOCTOU races or replace Windows handle-relative traversal and ACL
enforcement. See `docs/DEVICE_TASK_HANDLER_REGISTRY.md`.

## Task routing and consistency

Every task has an immutable task ID, owner ID, idempotency key, requested capability set, data classification, execution target policy, deadline, approval state and audit correlation ID.

Execution target policy is one of:
- `cloud_only`: execute on approved cloud workers only.
- `this_device_only`: execute on the named paired device; remain queued or expire if it is offline.
- `any_approved`: select an eligible cloud worker or explicitly enrolled device according to policy.
- `local_only`: do not upload task payload or local file content to the cloud; execute in the local agent and retain results locally unless the owner explicitly exports them.

Never silently move a local-only task to cloud. Never silently move a task requiring a local path, local application or desktop interaction to a cloud worker. If the selected target is unavailable, report waiting/offline or request a new owner decision.

Use lease-based claiming, bounded lease renewal, idempotent completion and explicit unknown-outcome states. A network timeout is not proof that a side effect did not happen. For file writes, use a staged patch/preview and atomic replacement where supported; preserve rollback evidence. Task cancellation is cooperative and must not claim a process has stopped until it is confirmed.

Conversation history is cloud-canonical only for cloud-enabled conversations. Local-only conversations stay on the device. Cross-device visibility requires an explicit cloud-sync setting and clear indication when content leaves the PC. Avoid bidirectional replication of SQLite database files; synchronize versioned domain events through authenticated APIs.

## Security requirements

1. Authenticate the human owner separately from the device. Device bearer credentials are distinct from browser sessions and must be scoped, revocable, rotated and stored hashed server-side.
2. Use short-lived one-time pairing challenges, rate limits, replay protection and audit events for pair, revoke and credential rotation.
3. Bind every device, task, approval and result to the authenticated owner. Never accept owner IDs from untrusted request bodies.
4. Use TLS with certificate validation. Do not disable verification. Prefer short-lived device credentials and consider proof-of-possession/mTLS for higher-assurance deployments.
5. Enforce capability allowlists server-side and again in the local executor. A manifest is a ceiling, not a grant; only owner-approved capabilities may be activated.
6. Treat task descriptions, model output, files, tool results and device metadata as untrusted input. Never let prompt text expand device privileges.
7. Require approval for high-impact actions and bind approvals to the exact action digest, device, workspace, expiry and one-time nonce.
8. Do not expose arbitrary shell, unrestricted filesystem, browser cookies, password stores, SSH keys or cloud instance credentials to remote tasks.
9. Protect cloud secrets with a dedicated secret store; do not bake API keys or device tokens into desktop bundles, logs, crash reports or source files.
10. Record audit events for enrollment, heartbeat anomalies, capability changes, task claim/completion, approval, revocation and data export without logging secrets or raw private content.
11. Apply request size limits, per-device quotas, rate limits, replay detection and protocol version checks.
12. Device revocation and owner erasure must invalidate credentials and stop leases before deleting associated records. Backup copies need tombstone/retention propagation.

## API and protocol shape

The implementation should evolve the existing authenticated device/inference APIs rather than create a second identity system. Proposed versioned resources:

- `POST /v1/devices/pairing-challenges` — authenticated owner creates one-time challenge.
- `POST /v1/devices/pair` — device consumes challenge and receives one-time credential.
- `GET /v1/devices` — owner lists enrolled devices and last-seen state.
- `POST /v1/devices/{device_id}/heartbeat` — device presence, protocol version and health.
- `GET /v1/devices/{device_id}/capabilities` — current server-authorized capability grants.
- `POST /v1/devices/{device_id}/revoke` — owner revokes device and active leases.
- `POST /v1/device-tasks` — authenticated owner enqueues a bounded device-targeted task with an idempotency key.
- `GET /v1/device-tasks` and `GET /v1/device-tasks/{task_id}` — owner-scoped task status.
- `POST /v1/device-tasks/{task_id}/cancel` — owner cancellation and lease fencing.
- `POST /v1/device-tasks/claim` — paired device claims an eligible task lease using its device credential.
- `POST /v1/device-tasks/{task_id}/complete` — paired device submits a bounded result or error under the exact lease token.
- Authenticated WebSocket `/v1/devices/connect` — server-to-device notifications over a device-initiated connection.

These are target contracts, not a claim that all routes already exist. Preserve the existing `DevicePairingService` and `AuthenticatedInferenceAPI` semantics where appropriate, but inference-job claiming alone is not a complete desktop companion protocol. Do not reuse inference endpoints for arbitrary filesystem or shell actions.

## Existing companion and distributed-inference work to reconcile

The historical backlog contains important implementations that must be reviewed and integrated in dependency order rather than recreated:

- **PR #531 — device heartbeat/capability registry:** its metadata-only, replay-resistant heartbeat service and tests have been ported into this integration branch. The authenticated API now exposes device-token heartbeat and owner-scoped presence listing. The historical PR remains a draft with a divergent base; do not merge it separately without reconciling the current port.
- **PR #1077 — heartbeat/reservation revocation fencing:** its pairing write-lock operations and atomic heartbeat/revocation boundary have been ported. Reservation invalidation remains optional and is not composed until the reservation authority is integrated.
- **PR #604 — device capacity reservations:** atomic RAM/CPU/GPU reservation authority and scheduler integration; still needs inference-worker dispatch/renewal integration.
- **PR #1091 — inference lease renewal and no-replay:** terminalizes expired claims as unknown outcome, adds owner-confirmed retry lineage, token-fenced renewal and local worker deadlines. This is a prerequisite for safely operating the existing inference worker; do not replace it with a generic task-queue retry policy.
- **PR #538 — paired remote inference transport:** fixed HTTPS claim/completion transport for the inference worker, not a general desktop command channel. Its dependency branch is divergent and must be reconciled with the newer lease and reservation work.
- **PR #1058 and related desktop onboarding/provider PRs:** reusable onboarding and provider-selection foundations; their UI and end-to-end integration remain separate work.

The no-replay inference lifecycle from PR #1091 is now present on this branch, but its remote worker transport and capacity-reservation dependencies still require reconciliation. The new `DeviceTaskQueue` in this branch is an additive service-layer experiment for bounded desktop tasks. It does not replace the metadata registry, capacity reservation authority, inference-specific worker protocol, or local desktop application. Its leases deliberately become unknown-outcome failures rather than automatically replaying side-effecting tasks. Each authenticated device poll now expires all globally expired leases before selecting work, so an offline device cannot leave an expired shared task stuck in `running` when another approved device reconnects; the original lease token is fenced and the outcome remains unknown. The old inference and device PRs above still need exact-head CI, review and bottom-up integration before enabling a production worker fleet.

## Delivery phases and acceptance

### Phase 1 — Cloud foundation
- Canonical API, persistent storage, auth/session security, task queue, approvals, health and backup/restore.
- OCI Oracle Linux 9 deployment with systemd, non-root service, TLS reverse proxy, firewall and tested restart/recovery.
- Acceptance: cloud chat and cloud-safe task continue while Windows devices are disconnected.

### Phase 2 — Windows companion enrollment
- Windows desktop shell, secure pairing, device list, heartbeat, reconnect and revocation.
- Acceptance: pair/revoke/re-pair tests; invalid, expired, replayed and cross-owner challenges rejected; no inbound Windows port required.

### Phase 3 — Local capability execution
- Workspace selection, capability manifest, task leases, progress/result protocol, approval UX, cancellation and audit.
- Acceptance: owner A cannot access owner B device; unapproved capabilities fail closed; local-only task payload never appears in cloud logs/storage; offline task remains queued; revoke stops new claims.

### Phase 4 — Unified daily-use experience
- Shared conversation view, cloud/local target selection, notifications, settings, voice controls and optional local model.
- Acceptance: same owner sees consistent cloud-backed history on desktop clients; local-only data remains local; interrupted connections recover without duplicate side effects.

### Phase 5 — Production release
- Signed Windows installer and update channel, software supply-chain evidence, independent security review, Windows clean-install/upgrade/uninstall tests, OCI restore drill, monitoring and incident runbooks.
- Acceptance: exact release commit passes required CI and all release-gate evidence is independently reviewed.

## Current implementation baseline and honest gaps

The repository already contains a `DevicePairingService`, owner-authenticated pairing-challenge/pair/list/revoke routes, and an authenticated inference-job API for paired-device inference. The inference API is composed into the API runtime when pairing and inference services are supplied. The desktop code also has an authenticated durable conversation composition and optional desktop dependencies. The inference worker client uses bounded HTTPS polling of fixed inference endpoints and now supports exact-claim lease renewal; it is not a general device command channel.

A new `DeviceTaskQueue` foundation is now exposed through `AuthenticatedDeviceTaskAPI` and composed by `api.runtime` when a queue is supplied. Owner sessions can enqueue, list, inspect and cancel tasks; paired-device bearer credentials can claim and complete only through lease-fenced endpoints. Owner identity comes from the authenticated session, not request data, and device identity comes from the paired-device credential. The API has focused authorization, owner-isolation, cancellation, claim/completion and runtime-composition tests, and the worker-process workflow now includes those tests on Windows and Linux. The canonical local web launcher composes the queue against the existing pairing database. **Important:** the launcher currently constructs the queue without a persistent capability-grant authorizer, so it intentionally remains deny-by-default: owners can stage and inspect tasks, but devices cannot claim them. The API is not yet a usable general task executor. A persistent owner/device capability-grant store now exists as an isolated foundation in `core/device_capability_grants.py`, with exact owner/device/capability scope, bounded expiry, revocation and append-only audit tests. It is deliberately not wired into the launcher or queue authorizer: the queue remains deny-by-default. Versioned reviewed manifest binding, a grant/approval API, outbound Windows task transport, a restricted local executor and workspace approval UX are still required.

These are useful foundations, but they do not yet establish the complete cloud-connected Windows desktop agent described above. In particular, do not claim that a Windows device can already execute general cloud-assigned local tasks, that desktop conversations already share the OCI canonical session, or that a production desktop installer and OCI 24/7 service are ready. Remaining implementation includes persistent cloud-backed desktop session integration, versioned capability manifests, a grant/approval API, outbound reconnecting task transport, a restricted local task executor and workspace approval UX, device-target-aware routing integration, OCI deployment composition, service hardening and end-to-end security/acceptance tests. The heartbeat/presence API currently reports bounded hardware/OS metadata only; it does not authorize or execute device capabilities.

## Developer preview: Windows heartbeat client

The current integration branch exposes a metadata-only heartbeat endpoint and a cross-platform client entry point:

```powershell
$env:YUKI_DEVICE_ENDPOINT = "https://YOUR_YUKI_OCI_HOST"
$env:YUKI_DEVICE_TOKEN = "<one-time paired device token>"
yuki-device-agent --once
```

Omit `--once` to send periodic heartbeat updates (default interval 30 seconds). The client requires HTTPS except for explicit loopback development, rejects redirects, bounds response bodies, and persists a monotonic sequence under a cross-process file lock with atomic replacement. Its hardware inventory is bounded metadata only; it does not upload files or execute tasks. The environment-variable token setup is a developer-preview bootstrap, not the final Windows credential-storage design. Use a dedicated Windows credential-store adapter before unattended production deployment. Do not expose the token in shell history or logs.

This command currently establishes device presence only. It does not start the remote inference worker, execute general device tasks, or establish cloud-backed desktop conversations.

### Device task transport foundation — implementation update

The paired-device client now has fixed HTTPS request methods for the existing task protocol:
- `claim_task()` posts only to `/v1/device-tasks/claim` using the paired-device bearer credential.
- `complete_task()` posts only to the task-specific completion endpoint and requires exactly one bounded JSON result or sanitized error code.
- Claim responses are schema-checked for task ID, task kind, capability, payload size, lease expiry and lease token before being returned to a caller.
- Redirects remain disabled, response bodies are bounded, and task API errors do not expose response bodies or credentials.
- Cross-platform CI includes the device client test module; focused tests cover claim, malformed lease rejection, authenticated completion and input validation.

This is transport only. The heartbeat loop does not claim or execute tasks, and the new methods are not automatically invoked. The handler registry remains empty by default; it is not an OS sandbox. No task handler is enabled in the launcher. Before execution is enabled, Yuki still needs a reviewed handler manifest, explicit owner/device capability grants and approvals, an OS-isolated executor with Windows ACL/handle-based path protections, cancellation and progress semantics, and end-to-end revocation/lease-expiry tests. Do not treat the transport methods as production-ready remote execution.

## Non-goals and safety boundaries

- No unrestricted remote shell or silent remote control of the Windows desktop.
- No automatic access to all user files, browser profiles, passwords, camera or microphone.
- No silent upload of local files or local-only conversation content.
- No autonomous privilege escalation, self-modifying production code or unreviewed worker activation.
- No claim of AGI/ASI based on architecture or agent count.
