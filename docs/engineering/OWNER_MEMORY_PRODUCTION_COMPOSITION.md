# Owner memory production composition

Status: architecture gate; implementation intentionally not enabled by the generic launcher.

## Decision

Yuki must have one host-owned owner-operation authority for all durable owner-scoped resources. The current integration branch uses `ConversationStore` as the SQLite owner-work fence for conversation writes, encrypted memory writes, learning writes, OAuth erasure and selected local adapters. The historical PR #1599 PostgreSQL coordinator is a separate authority with its own owner generation, operation leases, context-use gate and consent tables. These authorities must not be combined as independent sources of truth.

The generic launcher therefore keeps strict production memory disabled until one authority is selected and every resource adapter is bound to it. Do not weaken strict-mode checks to make memory appear available.

## Required lifecycle

### Ordinary memory mutation

1. Resolve the authenticated principal at the API boundary; never accept an owner ID from a request body as authority.
2. Acquire a short-lived owner-operation lease for the exact operation and current generation.
3. Enter the authority's protected resource boundary. Validation and the durable mutation must be serialized against erasure fencing; a validate-then-write sequence is insufficient.
4. Commit the resource mutation and its idempotency/audit evidence.
5. Release the lease in a `finally` path. Expired leases must not authorize late writes.

### Model-context use

1. Acquire a distinct context-use lease only while the owner's context gate is open.
2. Recheck consent and erasure state after lease acquisition, then construct the bounded context snapshot.
3. Hold/renew the lease for the entire interval in which retrieved owner context can influence model generation—not merely while reading the encrypted file.
4. If renewal fails or the lease is lost, cancel the generation or discard the result before it can be delivered. A caller that ignores the lease-loss signal is not safe.
5. Release the lease on success, provider failure, cancellation, timeout and shutdown.

### Consent withdrawal

1. Serialize competing consent transitions for that owner.
2. Close context admission and advance the context generation.
3. Wait for all prior-generation context-use leases to drain.
4. Persist the new consent value and its audit event atomically with reopening the context gate. If persistence or audit fails, leave the gate closed.
5. A restart must recover a closed gate from durable state without silently restoring consent.

### Account erasure

1. Atomically close ordinary owner-operation admission and advance the owner generation.
2. Wait for ordinary-operation and context-use leases to drain.
3. Revalidate the same fence at every resource-owning mutation boundary.
4. Execute each registered erasure adapter idempotently; retain request-bound evidence and tombstones.
5. Mark the owner erased only after every required adapter has independently confirmed cleanup. A missing adapter blocks completion.

## Storage and migration requirements

- Select one canonical durable authority. Do not let SQLite and PostgreSQL independently decide whether the same owner is fenced.
- Separate schema migrations from service construction. The PostgreSQL coordinator in historical PR #1599 currently opens a pool and runs schema creation/migration from its constructor; production deployment must move this to an explicit migration role/runner with least-privilege application credentials.
- Define a host-owned composition object that supplies the same authority instance to memory, learning, knowledge, OAuth, conversation and erasure adapters.
- Resource adapters must enforce admission at their own commit boundary. A shared coordinator alone does not make filesystem writes or unrelated databases transactional.
- For external filesystems, use per-owner serialization plus generation/tombstone checks and crash-recovery journals; do not claim cross-resource atomicity.
- Keep encryption keys owner-scoped, externally protected and independently destroyable. No plaintext fallback.
- Consent defaults to disabled. Memory preference capture, model-context consent and offline training/export consent remain separate controls.

## Required acceptance tests

- Concurrent process: memory write versus erasure fence; exactly one ordering wins and no late write occurs.
- Context generation: lease remains held through model response delivery; consent withdrawal blocks new context and drains prior use.
- Lease loss: renewal failure cancels/discards output; no context-bearing response is delivered after lease loss.
- Restart: recovery of active fences, expired leases, incomplete erasure stages and closed consent gates.
- Isolation: cross-owner lease, context, retrieval, consent and erasure attempts fail closed.
- Migration: application DB role cannot run DDL; migration role can upgrade from every supported schema version.
- Outage: coordinator, audit, keyring or resource-store failure leaves admission closed or operation uncommitted.
- Clean install, upgrade, backup/restore, erasure drill and exact-head CI must pass before enabling strict production memory.

## Historical capability reconciliation

PR #1599 contains useful PostgreSQL lease, owner-generation fencing, context-use lease, consent-transition and audit-chain primitives, plus focused tests. It is not a drop-in replacement for the current SQLite fence: its constructor performs DDL, it defines a separate owner authority, and its memory service API is not wired through the canonical launcher. Port the capabilities behind the above contracts only after the migration role and shared resource boundary exist.

The current branch's optional semantic memory reranker remains bounded and lexical-fallback capable, but that does not solve the owner-operation lifecycle. Semantic embeddings must remain local, transient and opt-in; model quality and latency must be benchmarked before choosing a default provider.

## Intelligence and learning boundary

Yuki can improve its assistance through explicit owner memory, retrieval, feedback, preference models, planning and measured evaluations without continuously updating foundation-model weights. Any future offline training requires separate opt-in, provenance, privacy screening, immutable evaluation splits, human promotion approval and rollback. AGI/ASI is a research aspiration, not a current product claim.
