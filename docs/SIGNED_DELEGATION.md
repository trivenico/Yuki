# Signed specialist delegation

Signed delegation is an execution provenance and scope check. It does not grant permissions,
replace owner approval, or replace TaskRuntime authorization.

## Required composition

For a deployment that enables signed delegation:

1. Create the owner's Ed25519 key outside this module, using a trusted key-management
   provider. Inject the private key into `Ed25519DelegationSigner`; never persist it
   in the delegation database.
2. Register and activate the recipient agent's public key in `AgentIdentityRegistry`
   after an explicitly authorized owner confirmation.
3. Configure `SpecialistAgentCoordinator` with an owner-specific signer resolver,
   `SignedDelegationStore`, and `require_signed_delegation=True`.
4. Configure `DelegationReplayStore` and `DelegationExecutionReceiptStore` on the
   same private SQLite database used by the workflow store.
5. Build the worker callback with `build_worker_delegation_verifier`. Its
   `owner_for_task` and `permission_scope_for_task` callbacks must resolve the
   owner and exact permission scope from authoritative task/coordinator policy
   records, not from the envelope, task text, handler input, or model output.
6. Pass that verifier, `require_signed_delegation=True`, and the receipt store to
   `build_registered_specialist_worker` or `SpecialistTaskWorker`.

The worker verifies signature, active issuer key, recipient, owner, task ID, action,
audience, exact permission scope, payload digest, and expiry before invoking a handler.
The receipt store atomically reserves the nonce and task execution, preventing an
automatic second invocation. A started receipt is not automatically reclaimed after
a crash; recovery requires explicit trusted reconciliation.

## Operational boundary

The worker currently marks its execution receipt terminal immediately after the
TaskRuntime terminal transition. These writes are sequential, not a single atomic
cross-table transaction. A process crash between them can leave a succeeded/failed
task with a `started` receipt. This fails closed against duplicate execution but
requires operator reconciliation. Do not treat receipt/task terminal state as a
single atomic commit until a shared transaction API is implemented.

The resolver callbacks are security-critical composition points. The library cannot
prove that an application callback is authoritative; production deployment must
wire them to authenticated owner/task records and test cross-owner, stale-key,
revoked-key, altered-payload, replay, and crash-recovery cases.

Signed delegation is opt-in. Deployments without the verifier continue to use the
existing worker policy and must not claim signed delegation enforcement.
