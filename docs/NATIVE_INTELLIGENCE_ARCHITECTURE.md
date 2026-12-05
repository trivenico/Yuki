# Native Intelligence Architecture

## Decision

Yuki is the product and owns its application intelligence. External model providers are optional adapters, not the system of record, security boundary, task authority, or required foundation for local product workflows.

This is an architectural direction, not a claim that Yuki already contains a trained foundation model or human-level autonomous reasoning engine.

## Ownership boundaries

- **Yuki core:** identity, conversation persistence, memory, deterministic planning, capability discovery, permissions, approvals, task state, audit, recovery, and user-facing workflows.
- **Native intelligence:** deterministic intent handling, policy-aware routing, retrieval over user-approved local material, structured planning, state machines, validation, and evidence-based synthesis. These capabilities must remain useful without a remote model.
- **Optional model adapters:** OpenAI, Gemini, Ollama, and future backends may provide language generation or model-assisted decomposition. They must implement narrow contracts and may not own permissions, persistence, or side-effect execution.
- **Execution boundary:** model output is untrusted input. Only Yuki's guarded tool/runtime layer may authorize and execute registered actions.

## Degraded operation

Yuki must start and expose its local/core workflows when no model is configured, credentials are absent, or a provider is unavailable. Model-dependent free-form generation may be reported as unavailable, but local commands, memory, task inspection, deterministic planning, approvals, and other independently implemented core features must not be disabled as a side effect.

No implicit cloud fallback is permitted. Provider selection and cloud routing remain explicit. A provider's configured/installed status must not be described as verified inference readiness unless the relevant check has actually run.

## Build sequence

1. Stabilize provider-independent application services and make startup independent of external model credentials.
2. Define and test deterministic native intent, planning, retrieval, and workflow contracts.
3. Keep model adapters behind the same narrow interfaces; test core workflows with providers absent.
4. Add optional local inference and optional remote adapters as interchangeable enhancements.
5. Evaluate native capabilities against fixed, versioned task suites before describing them as intelligent, autonomous, or production-ready.
6. Keep every side effect behind existing authorization, approval, audit, and recovery controls regardless of which model proposed it.

## Non-goals and claims discipline

- This decision does not claim that Yuki has trained its own foundation model.
- A deterministic planner or rules engine is not a substitute for general language understanding.
- A provider adapter is not an agent and cannot grant itself capabilities.
- A catalog entry or specialist profile is not a running model instance.
- Model unavailability must not be hidden by returning fabricated or mock-generated answers in production.

## Acceptance criteria

- A clean installation can launch Yuki's core interface without an API key or model download.
- Provider-independent commands and local workflows pass tests with all model adapters absent.
- Missing-provider behavior is explicit, safe, and does not silently substitute a test mock.
- Optional adapters can be enabled, selected, tested, and removed without changing core data formats or permission policy.
- Provider failures do not corrupt conversation/task state or bypass cancellation, audit, or recovery.

## Single-owner JARVIS operating model

Yuki is a single-owner personal system, not a multi-customer SaaS product. One human owner controls the system, its persistent personal context, connected devices, model choices, and privileged actions. The product should not introduce customer tenancy, organization administration, invitations, or multi-user collaboration as default product concepts.

This single-owner product model does **not** mean one shared credential or unrestricted agent authority:

- **Owner principal:** one durable owner identity established through an explicit first-run enrollment ceremony. Owner identity is distinct from a username, email address, browser session, or device.
- **Authenticated sessions and devices:** Windows PCs, laptops, and OCI-hosted Yuki instances authenticate as owner-controlled devices. Each device has its own revocable credential; copying a session token or database file must not create a new trusted device.
- **JARVIS executive principal:** the coordinator may plan, delegate, summarize, monitor, and request approvals. It is not the owner and cannot manufacture owner consent.
- **Specialist principals:** each agent has a distinct cryptographic identity and narrowly scoped, owner-authorized capabilities. Delegation binds owner, issuer, recipient, task, action, audience, permission scope, payload digest, expiry, and nonce. A specialist cannot delegate authority it does not possess.
- **Approval boundary:** high-impact actions (security settings, external communications, purchases, destructive file/database changes, key rotation/revocation, model promotion, and self-upgrades) require explicit owner approval unless a narrowly defined policy has been deliberately configured by the owner.
- **Personal memory:** memory belongs to the single owner and is encrypted at rest where supported. Agents receive only task-scoped context; they do not receive unrestricted access to all personal memory by default.
- **Recovery:** owner recovery is a separate, documented ceremony using a recovery credential or trusted device. Losing one device must not silently transfer owner identity to another device or to an agent.
- **Audit:** record which owner session authorized an action, which JARVIS/agent identity proposed or executed it, the delegated scope, approval reference, and resulting state. Never log secrets or raw private keys.

### Product implications

- Optimize the primary experience for one person: one personal workspace, one owner memory graph, one JARVIS conversation surface, and one executive activity feed.
- Support multiple owner-controlled devices and local/OCI deployment without creating multiple human tenants.
- Keep local inference and self-hosted models first-class; the owner chooses where private data and inference run.
- Make JARVIS proactive but permission-aware: it may notice, prepare, recommend, and queue work; it must not infer consent from silence or prior unrelated approvals.
- Keep agent orchestration invisible when appropriate but inspectable on demand: show the owner what was delegated, why, with which authority, and whether it completed.
- Treat owner identity and signing keys as foundational security infrastructure. Prefer OS credential stores or hardware-backed keys; private signing keys never belong in SQLite, prompts, logs, or model context.

### Acceptance criteria

- A fresh installation creates one owner through an explicit bootstrap flow; it does not expose public self-service account registration.
- The same owner can securely enroll more than one device, revoke a lost device, and recover access without changing ownership.
- No specialist can act as the owner, approve its own privileged work, expand its delegation scope, or use another agent's identity.
- Owner authorization is checked server-side for every privileged operation; UI visibility is never treated as authorization.
- Owner memory access is scoped, auditable, and independent from the model provider.
- The system remains usable on a personal Windows machine and an owner-controlled OCI deployment without requiring a multi-tenant control plane.

These are target architecture and acceptance criteria, not a claim that every bootstrap, device-enrollment, recovery, or memory-encryption workflow is already implemented.

### Single-owner authentication implementation

`core.auth.SingleOwnerAuthService` reuses Yuki's existing password hashing, lockout, opaque session-token hashing and session revocation implementation while enforcing the personal-product account policy. It supports one-time `bootstrap_owner`, rejects public `create_account`, and refuses to open a legacy database containing more than one account until an explicit migration policy is chosen. It does not silently select an owner or delete legacy accounts.

This service is a policy primitive; the deployment composition must instantiate it instead of the general-purpose `BuiltInAuthService` for the single-owner JARVIS product path. The general-purpose service remains available for existing compatibility paths. Device pairing remains a separate owner-authenticated service: the host must derive `owner_id` from the authenticated session and must never accept it from an untrusted request body.

## Single-owner product and device trust model

Yuki is a personal AI operating system for one human owner, not a multi-tenant SaaS product. The owner is the sole human authority. JARVIS is the executive coordinator; specialist agents are separately identified, least-privileged workers operating only under owner-authorized delegation. An agent cannot create or elevate the owner, enroll an unapproved device, grant itself permissions, or treat silence as approval.

The initial owner identity is bootstrapped once. Public account creation is disabled by the single-owner authentication service, and an existing database containing multiple accounts is rejected until an explicit migration policy is supplied. The owner cannot be disabled through inherited account-management methods. This service is a foundation; the embedding application must explicitly select and integrate it before the product can claim single-owner enforcement end to end.

Windows and OCI are trusted compute locations, not separate users or tenants. Device pairing uses short-lived, single-use enrollment codes and stores only hashes of device bearer credentials. Device listing and revocation are owner-scoped. Pairing credentials authenticate a device to the pairing service; they do not independently grant owner privileges or authorize high-risk actions. The host must expose pairing only behind an authenticated owner session and protected transport, and must re-check device revocation at each authenticated operation.

The intended next security layer is a cryptographic owner identity and device key enrollment: device-held signing keys, owner-approved public-key registration, signed challenges with freshness/replay protection, revocation checks, and a recovery procedure that does not accept an agent, database copy, or possession of a device token as proof of ownership. Hardware-backed key storage should be used where available, with a clearly disclosed protected-software fallback. No private owner key should be stored in the application database.

Until that layer is implemented and integrated, Yuki must describe device pairing accurately as bearer-token pairing, not as cryptographic device attestation or hardware-backed identity.

### Ed25519 device proof service primitive

`core.device_pairing.DevicePairingService` now supports an optional Ed25519 device-key enrollment path. A device may submit a 32-byte raw Ed25519 public key while redeeming a short-lived, single-use owner-created pairing code. The service persists only that public key; the private key must be generated and retained by the device.

For key-enrolled devices, the service issues a short-lived challenge containing a random nonce and a domain-separated message bound to the challenge ID and device ID. The device signs that exact message. Verification checks the enrolled public key, expiry, revocation, and one-time challenge consumption; challenge consumption is serialized transactionally to prevent concurrent replay. Invalid signatures do not consume the challenge, so the legitimate device can retry. Key-enrolled devices are not accepted through the legacy bearer-token authenticator.

This is a service-level primitive, not yet an end-to-end device trust claim. The embedding application must still expose enrollment only to an authenticated owner session over protected transport, deliver the pairing code securely, generate/store private keys in Windows Credential Manager/DPAPI or hardware-backed storage where available, and integrate signed proof into every device-authenticated API operation. Key rotation, recovery, and hardware-backed attestation are not implemented by this primitive. Existing devices without public keys remain on the explicitly weaker legacy bearer-token path until re-enrolled.

### Signed device requests at the inference API boundary

The authenticated inference API now exposes an Ed25519 device-proof path for key-enrolled workers. The owner-authenticated pairing-code redemption accepts an optional base64-encoded raw public key. The device obtains a fresh challenge and signs a canonical request context binding the HTTP method, route path, and SHA-256 digest of the canonical JSON body. The API consumes the challenge once and passes the verified device identity into the inference job service, which rechecks active device status inside the same SQLite transaction as claim/completion. This prevents a previously verified proof from bypassing a concurrent device revocation.

Key-enrolled devices receive no usable bearer token and are excluded from bearer-token lookup. Existing keyless devices remain on the compatibility bearer path. The signed API path proves possession of the enrolled key; it is not hardware attestation. Protected private-key storage, key rotation/recovery, public-endpoint rate limiting, and deployment-wide HTTPS remain rollout requirements. See [Phase 160](PHASE160_AUTHENTICATED_DEVICE_INFERENCE_API.md) for the request signing contract.
