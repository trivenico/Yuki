# Signed specialist delegation protocol

## Purpose

Yuki can use Ed25519 signatures to establish the provenance and integrity of a
JARVIS-to-specialist delegation envelope. The implementation in
`automation/signed_delegation.py` is a protocol primitive; it is not yet wired
into the specialist worker's claim/dispatch path.

## Envelope contents

A version-1 envelope signs a canonical JSON representation of:

- issuer agent ID and versioned signing key ID
- intended recipient specialist ID and audience
- authenticated owner ID
- durable task ID, action ID, and idempotency key
- bounded permission-scope identifiers
- SHA-256 digest of the exact task payload bytes
- issue time, expiry time, and a cryptographically random nonce

The signature uses Ed25519 with the domain separator
`YUKI-DELEGATION-ENVELOPE-ED25519\0`. The signer receives an injected private
key object; private key bytes are never written to SQLite. Public keys are
resolved through a trusted callback keyed by issuer and key ID.

The envelope contains routing metadata and a payload digest, not the user
prompt, evidence bytes, credentials, model output, or other sensitive payload.

## Required execution sequence

The eventual worker integration must enforce this order:

1. Authenticate the worker process and resolve the durable task from the trusted
   task store.
2. Resolve the signed envelope from a trusted owner-scoped delegation registry;
   never accept a worker-supplied envelope as authority.
3. Reconstruct the exact canonical task payload from the authoritative task
   record and verify its SHA-256 digest.
4. Verify issuer/key status, Ed25519 signature, owner, task, action, recipient,
   audience, permission scope, issue time, and expiry.
5. Verify the signature and trusted task policy, then atomically reserve a
   `started` execution receipt and consume the nonce in one SQLite transaction.
6. Independently enforce current Yuki authorization, task approval, lease
   ownership, specialist enablement, action allow-list, and any owner consent.
7. Execute the bounded handler. Commit the task terminal transition, task event,
   and receipt finalization in one workflow-journal transaction. Cancellation
   also marks a started receipt interrupted in the same transaction.

A signature is provenance, not authorization. A valid envelope must never
bypass `TaskRuntime` permission checks, explicit approval, owner confirmation,
or task lease checks. A missing verifier, unknown/revoked key, unavailable
replay store, expired envelope, payload mismatch, or failed authorization must
fail closed before specialist execution.

## Replay and retry semantics

Nonce uniqueness is durable across restarts and keyed by issuer, audience, and
nonce. The verifier requires the replay store, execution receipt store, and
workflow store to share one SQLite database. Signature and policy checks happen
before the transaction; nonce insertion and receipt reservation happen together.
The worker then finalizes task state, task event, and receipt together for both
success and failure. Cancellation atomically interrupts any started receipt.
A process crash while a handler is running leaves the receipt started; this
requires explicit reconciliation and must never trigger blind handler replay.
Do not simply permit nonce reuse.

The host must construct `DelegationReplayStore` and
`DelegationExecutionReceiptStore` with the same database path as
`WorkflowRunStore`. Signed-only worker construction rejects a split workflow
and receipt journal. The immutable signed-envelope store may remain separate
because it is read-only during verification.

## Key lifecycle

- Generate Ed25519 keys with the maintained `cryptography` library.
- Keep private keys in the OS credential store or a hardware-backed provider.
- Publish only public keys through the owner-scoped
  `AgentIdentityRegistry` in `automation/agent_identity_registry.py`.
- Registering, activating, and revoking keys requires a trusted authorization
  callback and explicit confirmation. SQLite enforces allowed lifecycle
  transitions; revocation is terminal and key material/identity rows cannot be
  updated or deleted through ordinary database operations.
- Use immutable versioned key IDs; retain retired public keys for verification
  while valid envelopes may still need verification. Revoked keys fail closed.
- Activate a replacement key explicitly; never silently regenerate missing
  keys or trust a key supplied by a task.
- Store only raw public key bytes in the registry. Private-key creation,
  persistence, signing and recovery remain the responsibility of a host OS
  credential-store or hardware-backed provider.

## Current limitations

- This PR adds the envelope signer, verifier, and durable replay store, plus
  unit tests. `SpecialistTaskWorker` now exposes a trusted
  `verify_delegation(task, agent_id)` callback that runs after the task is
  claimed but before the specialist handler. Set
  `require_signed_delegation=True` to fail closed when no callback is
  configured. Parallel worker pools preserve this setting and callback.
- `SpecialistAgentCoordinator` can now issue and persist envelopes during
  task materialization when configured with an owner-scoped signer resolver
  and `SignedDelegationStore`. It signs the exact canonical task-step payload,
  action, specialist recipient, owner, permission scope, task ID and stable
  idempotency key. On retry it reuses the existing immutable envelope rather
  than generating a new nonce/signature.
- Configure the coordinator with `require_signed_delegation=True` to reject
  missing signer/store configuration. The worker host must separately provide
  a trusted `verify_delegation(task, agent_id)` callback and set
  `require_signed_delegation=True`. That callback must resolve task ownership
  from trusted coordinator/task state, load the envelope from
  `SignedDelegationStore`, reconstruct the exact task-step bytes, resolve the
  public key through `AgentIdentityRegistry.resolve_public_key`, and call
  `Ed25519DelegationVerifier.verify_and_consume`. The
  `build_worker_delegation_verifier()` factory assembles this callback from
  the immutable store, identity registry, replay store, trusted owner-for-task
  resolver and trusted permission-scope-for-task resolver. It reconstructs
  the canonical task payload and verifies the exact permission scope,
  recipient, action and audience before consuming the nonce.
- Never pass envelopes through untrusted task descriptions, model output or
  worker arguments. Do not enable signed-only workers until both issuance and
  trusted verification callbacks are configured.
- The host must install the optional `cryptography` dependency (already listed
  in the production-storage and desktop extras).
- The owner-scoped public-key registry and revocation lifecycle are now
  implemented. The host must inject its authorization callback and connect the
  registry resolver to `Ed25519DelegationVerifier`; the registry does not
  provision or persist private signing keys.
- SQLite nonce state is suitable for a single local/OCI instance. A multi-node
  deployment must use a shared transactional store with equivalent uniqueness
  guarantees.
- A local attacker controlling both the Yuki process and its OS key store can
  still misuse signing keys. Hardware-backed keys and independent audit
  anchoring remain deployment hardening work.

## Interrupted execution inspection

TaskRuntime exposes an owner-authorized, read-only inspection method for a signed execution receipt. The caller must hold `agent:delegation:reconcile` for the exact task. The workflow journal and receipt store must resolve to the same SQLite file. The response is a redacted projection: task state/version, lease owner/expiry and active status, receipt identity/digests/state, and recent event sequence/type/timestamps. It does not return task definitions, results, nonce values, event payloads, or raw delegation envelopes. Inspection never changes state, reclaims a lease, or replays a handler. A started receipt remains unresolved; explicit state reconciliation is a separate follow-up and must require stronger evidence and owner confirmation.
Expired-lease recovery is also receipt-aware: when the shared workflow database contains the delegation receipt table, `recover_expired_with_events()` marks the matching started receipt `interrupted` in the same SQLite transaction that interrupts the task and appends its task event. Legacy workflow databases without that table remain supported. This records that the lease expired; it does not establish whether an external side effect occurred and never retries the handler.
