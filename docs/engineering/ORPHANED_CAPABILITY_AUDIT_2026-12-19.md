# Yuki orphaned capability audit — 19 December 2026

This audit compares selected open historical pull requests with the current
`integration/conversation-erasure-knowledge-dec19` branch. It records capability
presence, missing integration dependencies, and safe next actions. A file being
present does not prove that its feature is reachable, authorized, or production
ready.

## Current integration baseline

- Active PR: #1606 — owner erasure fences and citation-aware conversation runtime.
- The runtime creates one `ConversationStore` and binds the authenticated
  `OwnerMemoryService`, learning service, and OAuth connection registry to that
  exact owner-work fence where those services are supplied.
- Account-erasure HTTP intake persists an owner-bound request and revokes
  sessions. A trusted deployment supervisor and complete erasure-adapter
  composition are not automatically created by the generic launcher.
- Learning reconciliation primitives have now been selectively ported:
  owner-filtered durable task-event pages, compare-and-swap per-owner cursors,
  schema-v2 experience records with source-event idempotency, and a separately
  host-authorized bounded replay method on TaskRuntime. The background worker,
  lease and lifecycle composition remain disabled pending integration.
- The optional account-erasure scheduler is host-injected and remains off by
  default. This is intentional: the public API must not choose worker identity,
  adapters, or deletion targets.
- Strict production mode currently rejects optional features that have not yet
  been composed with the same central authorization boundary. Do not relax
  those checks to make the UI appear more complete.

## Historical capability reconciliation

| Source PR | Capability | Present on current branch | Remaining work |
|---|---|---|---|
| #1595 | Owner-scoped consent, experience and preference stores, insight analysis, preference recommendations | Core learning service, preference store, insight engine and CLI learning commands are present | Reconcile durable task-event feedback, replay cursor, authenticated feedback/preference API routes, and supervised reconciliation as one tested unit |
| #1595 | Learning reconciliation worker and supervisor | `automation/learning_reconciliation.py`, `automation/learning_reconciliation_supervisor.py`, and `automation/maintenance_lease.py` are present on this branch, with focused regression suites and CI registration | Keep workers disabled by default until the canonical launcher supplies a trusted owner enumerator, separate maintenance authorizer, shared erasure-fence identity, lease lifecycle, restart/recovery and outage evidence |
| #1600 | Owner-scoped OAuth registry, credential vault and erasure service | OAuth erasure service and local registry/vault files are present | Compose the same runtime-owned fence, trusted provider revoker, evidence receipts, and lifecycle adapter; local token deletion alone is not remote revocation |
| #1603 / #1605 | Knowledge Core, guarded tool protocol, citation validation | Knowledge runtime and protocol foundations are present in the integration lineage | Keep host-owned database/workspace trust anchors and central authorization; complete owner-erasure adapter composition and recovery tests |
| #1585 | Approval-bound sandbox execution and evidence staging | Sandbox runtime and supporting foundations are present | Require real isolation backend, host attestation, approval-bound identity, durable evidence and independent security review; host execution is not a sandbox |
| #1578 / #1555 | Provider health, specialist manifests, activation, hosted control plane and audit | Provider health and specialist runtime components are present | Reconcile desktop/API parity, dependency lineage, bounded worker lifecycle, and exact-head full quality gates |
| #1607 | Measurable agentic-intelligence and safe-learning roadmap | Roadmap PR exists separately | Keep research claims evidence-based; do not claim AGI/ASI or continual foundation-model weight updates |

## #1595 learning reconciliation dependency chain

The missing background reconciliation modules are not safe to copy in isolation.
The historical PR's worker calls `TaskRuntime.reconcile_learning_events()`,
which itself depends on additions to:

1. `automation/task_runtime.py`: task feedback validation, a separate trusted
   maintenance authorization callback, content-free event replay and idempotent
   learning writes.
2. `automation/workflow_store.py`: atomic terminal-task feedback, owner-hashed
   event listing, per-owner replay cursors and compare-and-swap cursor advance.
3. `learning/service.py` and the experience/preference stores: source-event
   idempotency and consent/lifecycle serialization.
4. `api/conversations.py`: authenticated feedback and pairwise-preference
   routes with strict payload validation, rating/outcome consistency, replay
   IDs and recommendation-only reads. TaskRuntime now also accepts one
   owner-bound feedback event for terminal tasks, persists it atomically and
   replays it through the durable cursor if the learning write fails. API and
   task-runtime regression tests are in place; exact-head CI remains pending.
5. `automation/maintenance_lease.py` and the supervisor: explicit host startup,
   single-leader lease, bounded batches, cancellation and graceful shutdown.
6. Regression tests for cursor replay, owner isolation, duplicate events,
   consent revocation races, authorization failure, lease takeover, restart and
   shutdown.

The current integration branch now exposes
`TaskRuntime.reconcile_learning_events` behind a separate trusted host
authorization callback. The durable event query and cursor are owner-scoped,
and experience/preference writes are idempotent by source event ID.
Terminal-task feedback is atomically appended to the workflow journal, is
owner-bound and single-submission, and is replayed after learning-ledger
outages. Task creation can persist validated task-family/strategy labels;
completion/failure records strategy-specific outcomes and the owner-scoped
service exposes evidence-thresholded advisory recommendations. Authenticated
preference/feedback and recommendation endpoints are restored. The worker,
supervisor and lease modules are present and their tests are registered in the
learning CI workflow. The local specialist runtime also now
injects an owner-scoped learning service into TaskRuntime; local learning
remains disabled until explicit consent and does not imply model training. They remain intentionally unstarted:
the canonical launcher does not yet inject a trusted owner enumerator and
separate maintenance authorizer, and the learning service is not yet composed
with the exact runtime-owned erasure fence. The safe next sequence is to
validate the isolated worker tests, then wire trusted host lifecycle ownership
only after shared-fence identity is proven. Never start a background learning thread from import or generic
launcher construction.

## Production composition findings — 20 December 2026

### Cloud consent and multi-user provider identity

The authenticated consent API resolves a session and derives a human
`Principal` from `ProductionSecurityContext`; the grant service binds the
grant to that principal, task, classification, prompt digest and destination
digest. The API wrapper is available through `build_conversation_runtime`,
but the canonical launcher currently only forwards an optional
`cloud_consent_grant_service`; it does not construct the service with a
trusted owner-approval verifier and durable consent audit writer.

Do not solve this by creating one `Principal` at process startup and injecting
it into `HybridProvider`. A multi-user server must resolve the authenticated
owner for each request and ensure the same identity is used for grant issue,
authorization, single-use consumption and dispatch. Provider identity,
prompt digest and current policy revision must be recomputed immediately
before the cloud request. The legacy provider API remains local-only. Cloud
routing remains disabled until host composition and tests prove cross-owner
isolation, expiry, revocation, replay rejection, restart durability and
fail-closed audit behavior.

### Learning and storage lifecycle

The consent-aware learning stores, event replay, reconciliation worker,
supervisor and maintenance lease are present in the current integration
lineage. The canonical host still lacks the complete trusted owner enumerator,
separate maintenance authorization and shared owner-erasure-fence composition
required to start background reconciliation. Keep the worker inert until
those exact dependencies are injected and restart/lease-takeover/erasure-race
tests pass.

Storage routing and health checks are implemented as explicit primitives and
facades, but they are not yet the authoritative router for every canonical
request path. The PostgreSQL owner-operation coordinator remains deferred
because its historical constructor performs schema DDL; redesign migration
ownership before porting it into production lifecycle code.

## Integration rules

- Treat old PRs as capability sources, not merge instructions.
- Inspect the exact changed-file diff and parent/base lineage before porting.
- Never overwrite a newer integration file with a historical branch version.
- Keep local preference capture consent separate from offline training/export
  consent. Neither consent setting trains model weights.
- Conversation adaptation should use explicit memory, retrieval, feedback and
  measured evaluation. Any future offline training/export requires provenance,
  privacy screening, immutable data splits, human promotion approval and
  rollback.
- Merge only after exact-head CI, security checks, migrations, clean install,
  recovery and acceptance tests are terminal and green.

## Next engineering sequence

1. Validate the preference/feedback routes and terminal-task feedback replay
   on exact-head CI; the current TaskRuntime entry point is owner-authorized,
   while a hosted task HTTP surface remains a separate integration task.
2. Run the bounded worker, supervisor and maintenance lease regression suites;
   keep the background worker disabled by default.
3. Wire the supervisor into ASGI startup/shutdown only with explicit host
   owner enumeration, a separate maintenance authorizer and a bounded lease.
4. Wire the trusted maintenance authorizer only after the deployment identity
   and exact shared owner-erasure fence are validated.
5. Continue account-erasure adapter integration independently; the learning
   reconciler must stop on an active erasure fence and must not advance its
   cursor when a ledger write fails.


### Audit correction — learning worker files are already ported

The historical-capability table above now reflects the current tree: the learning reconciliation worker, supervisor and maintenance lease modules are present, not absent. Their isolated implementation and regression tests have been ported. The remaining gap is trusted host composition and lifecycle ownership; do not re-port these modules or start them from generic launcher construction.

## Follow-up engineering review — 19 December 2026

### Exact-head integration snapshot

The following open draft PR heads were rechecked against GitHub Actions. These are independent commits and their workflow results must not be combined into a single release-green claim.

| PR | Head | Observed state at review |
|---|---|---|
| #1606 | `f30ad538f42a9034bd31d121bc1e9fbd26d7bc7b` | New workflow matrix queued; no terminal full-matrix result established |
| #1608 | `3899f18947b2b2ae3db086df75f6a53d1ec1270b` | Most observed jobs succeeded; quality gates queued, unified task runtime queued, learning regressions in progress |
| #1609 | `67cb308158c6b11dad07613c28dbe214573e78ad` | Several jobs succeeded; quality and learning regression workflows queued, other jobs still running |
| #1610 | `77af48dda753355d86f23ae5e031ed495b815a37` | Most jobs queued; a small subset had completed successfully |

All four remain open draft PRs. #1608, #1609 and #1610 are based on the previous #1606 base SHA (`e83a9836884b8741116210f100b0d4520dcfe399`), while #1606 has since advanced to `f30ad53`. Reconcile each branch deliberately and rerun its full workflow matrix on the resulting exact head before considering integration.

### Classified cloud-consent composition finding

PR #1610 contains the durable consent-grant store, one-shot authorization policy, grant issue/revoke service and HybridProvider authorization checks. Review of the canonical launcher and runtime composition on that branch found no injection of a host-owned `CloudConsentGrantService`, consent store, authenticated approval verifier or audit writer into the application composition root. The grant service therefore is not yet demonstrated as an owner-facing end-to-end capability.

Required follow-up:
- Construct and own the consent store through trusted deployment configuration; include schema readiness and close behavior in the application lifecycle.
- Bind grant issuance to authenticated session evidence and the exact owner, task, classification, prompt digest and destination/provider identity.
- Expose only narrow authenticated approval and revocation routes; never accept a caller-supplied boolean as approval evidence.
- Ensure the exact same authenticated principal, authorization gateway, policy revision and durable audit writer guard each cloud dispatch.
- Prove one-shot consumption, replay denial, owner isolation, expiry, audit outage, process restart and provider identity stability through the canonical launcher/API.
- Revalidate or snapshot provider/model/endpoint identity at the actual dispatch boundary to prevent a mutable provider configuration from changing after authorization.

This finding was posted to PR #1610. Keep the PR draft until the trusted composition and end-to-end evidence exist.

### Historical capability recovery priorities

- #1498 is a broad 301-file shared-runtime lineage. Do not cherry-pick it wholesale. Inventory its Brain, desktop, persistent chat, provider health, skill and specialist subsystems against the current canonical composition, then port only independently testable capabilities with their dependency and security boundaries.
- #1578 is a smaller provider-health/desktop-specialist integration on a separate hosted-control-plane lineage. Compare it with #1555 and current #1606 runtime ownership before porting.
- #1594 is only partially reconciled by #1610; the durable grant service is not production-integrated until the composition requirements above are met.
- #1595's historical learning worker, supervisor and lease files are already present. The remaining work is trusted host enumeration, maintenance authorization, shared erasure-fence identity and supervised lifecycle—not copying those files again.
- #1600's local OAuth credential erasure and #1608's remote provider revocation are distinct responsibilities. Both require evidence receipts and host-owned lifecycle composition.
- #1603/#1605 Knowledge foundations are present in the integration lineage; continue to prioritize canonical runtime injection, owner isolation, migration/recovery and erasure rather than duplicate historical implementations.

### Next engineering batch

1. Reconcile the three stacked PRs to the latest #1606 head without dropping their unique commits.
2. Complete and test cloud-consent host composition before enabling cloud routing in production.
3. Complete shared-fence account erasure across memory, learning, Knowledge, OAuth, devices and artifacts.
4. Reconcile #1498 and #1578 subsystem-by-subsystem for the usable desktop/Brain experience.
5. Establish a clean-install path and first-run acceptance suite before claiming Yuki is ready for everyday use.

### Follow-up verification — memory and OAuth erasure lineage

A second source-level comparison was performed against #1599 and #1600 after the runtime lifecycle changes.

- #1599 adds PostgreSQL-backed cross-process owner-operation fencing and PostgreSQL memory-consent storage, plus production bootstrap and dedicated erasure/fencing tests. These files are **not present** on the current #1606 branch. The existing OwnerMemoryService supports an injected work_fence_store, but the canonical launcher currently composes the process-local MemoryConsentStore / OwnerMemoryContextFactory only in non-strict mode and does not inject the PostgreSQL coordinator. Therefore multi-process production memory erasure is not complete. Do not copy the PostgreSQL files alone: first reconcile schema/migration ownership, database pool lifecycle, transaction/lock semantics, shared-fence identity, and strict production bootstrap; then port the focused cross-process tests with the runtime composition.
- #1600's original owner-wide delete_owner adapters are superseded by the stronger current OAuth erasure state machine. Current registry and vault methods require the exact in-progress request_id, persist owner tombstones, verify no rows reappear, and are orchestrated by OAuthErasureService. The current OAuth tests already cover the base credential and registry behavior, but the historical PR's explicit owner-wide deletion/rollback tests are not present in their original form. Preserve the request-fenced contract; do not port the older unfenced signatures.
- #1608 remains the missing host-composition layer for remote provider revocation. The local OAuth erasure service exists, but the canonical launcher/runtime does not yet accept and own the host-configured revoker service through the complete account-erasure adapter chain. Remote provider revocation must remain unavailable rather than silently treated as complete until that composition is reconciled and restart-recovery tests pass.

These findings distinguish code presence from production reachability. They also prevent two unsafe recovery shortcuts: enabling local memory consent in a multi-worker deployment without a shared durable coordinator, and deleting OAuth credentials without a confirmed, request-bound remote revocation receipt.


### Live branch refresh — 19 December 2026 (latest observed)

The integration head has advanced to `8a30a541d9a2e456bf0c99f828a6415aa1c669c1`
(the documentation-only commit recording memory/OAuth erasure gaps). Recompare
stacked branches against this exact head before any cherry-pick or merge:

| PR | Head branch | Ahead | Behind | Current disposition |
|---|---|---:|---:|---|
| #1608 | `fix/host-owned-oauth-erasure-composition-dec19` | 6 | 14 | Diverged; preserve unique OAuth composition and recovery tests, reconcile launcher/runtime and lifecycle changes deliberately |
| #1609 | `test/learning-strategy-recommendations-dec19` | 1 | 14 | Diverged; its learning advisor regression test file was already selectively ported to #1606; verify exact content before closing or retaining the draft |
| #1610 | `integration/classified-cloud-consent-dec19` | 7 | 14 | Diverged; preserve cloud-consent store/policy work, but do not enable cloud dispatch until trusted canonical host composition and end-to-end tests exist |

For exact #1606 head `8a30a541d9a2e456bf0c99f828a6415aa1c669c1`,
the latest observed push workflow set contains eight queued/pending workflows:
Yuki quality gates, consent-aware learning regressions, durable workflow store,
workflow engine safety, dependency manifest audit, inference payload encryption,
execution evidence staging, and authentication/login abuse regressions. Their
jobs were still queued when inspected. The earlier runs on commit
`200240784e19b3b10da5711139023f67712cc5a4` were cancelled; cancellation is
not a test failure, but it is also not a pass. No exact-head green CI claim is
established by this snapshot.

The current PR metadata reports #1606 open/draft and mergeable; the three
stacked PRs are also open/draft. GitHub's mergeability flag is not a substitute
for reconciliation, exact-head CI, security review or release acceptance.


### OAuth erasure composition port — 19 December 2026

The host-owned OAuth erasure composition from historical PR #1608 has now
been selectively ported onto the current integration branch:

- `api/launcher.py` accepts an explicitly host-supplied
  `OAuthErasureService` and forwards it into the canonical runtime.
- `api/runtime.py` validates the service type and requires its
  `work_fence_store` to be the exact conversation store owned by the runtime.
  The service is retained by `ConversationRuntime` and supplied to the
  account-erasure scheduler unless a separately host-supplied service is
  explicitly passed at supervision configuration.
- Launcher and runtime tests cover host forwarding, exact-fence acceptance,
  and rejection of a service bound to a foreign fence.
- The restart-recovery regression from #1608 was ported to reconstruct the
  OAuth registry, credential vault and conversation store after interruption,
  verifying that confirmed provider revocation is not repeated while local
  cleanup completes.
- Added `docs/security/OAUTH_ERASURE_RECOVERY.md` documenting ambiguous
  journal handling and operator recovery boundaries.

This is a selective integration, not proof that remote revocation is enabled
in production. The host must still construct the registry, vault, trusted
provider revoker and OAuthErasureService with deployment-owned secrets and
configuration, then pass the service to `create_app`. The erasure supervisor
remains opt-in and requires the host to supply the complete adapter set.
No default revoker is synthesized, and no ambiguous provider outcome is
automatically retried.

The code/test changes were pushed as commits
`186279027f5dfb8b153ce57e2770db2791e6b8ba`,
`4576334254f7d5402ab15909cb3e177c55ea42f1`,
`e747cea9d42e966290b601bb3094b71d6b5b09a2`,
`022e3556b7166520794d359122eefe10515da700` and
`dfd05ea42673335a7c1c3886186dc29521c3694c`; the recovery runbook is
`33268e2073c78443ede17d9ac5bdb72f3d67e3d8`. The latest PR #1606 head is
`33268e2073c78443ede17d9ac5bdb72f3d67e3d8`. Its pull-request workflow
matrix was observed queued/pending at the time of this update; no test pass
is claimed until the jobs reach terminal states.


### Classified cloud-consent security review — 19 December 2026

Historical PR #1610 retains valuable primitives: SQLite/PostgreSQL one-shot
grant stores, a grant issuance service that requires a trusted approval
verifier and audit callback, a policy adapter that consumes a bound grant,
and local-first classified routing. The work is **not yet production-enabled**.

The review comment on PR #1610 (GitHub issue comment 7867210458) records these
integration blockers:

1. The #1610 changed-file set does not compose
   `CloudConsentGrantService`, its store, authenticated approval verifier and
   durable audit writer into the canonical `api/launcher.py` /
   `api/runtime.py` application path. No authenticated owner-facing grant
   issue/revoke flow is integrated there.
2. Cloud provider destination identity is derived before authorization and
   dispatch, but the provider's model or endpoint may be mutable. The exact
   authorized destination must be immutable or revalidated immediately at
   dispatch to prevent a time-of-check/time-of-use redirect.
3. Canonical end-to-end tests are still required for grant issue, explicit
   approval denial, revocation, replay, expiry, owner mismatch, audit outage
   and restart recovery.
4. PostgreSQL schema creation/privileges must remain on the registered
   migration path; runtime roles must not silently gain schema-owner rights.
5. Cloud routing remains disabled unless the complete trusted host composition
   exists. Local-only defaults and no implicit cloud fallback are invariants.

The #1610 branch remains 14 commits behind and diverged from the current
integration line in the last comparison. Preserve its useful store/policy
work selectively; do not wholesale merge it. A failed audit after grant
consumption may require the owner to approve again; that is acceptable only
if it remains fail-closed and is documented.

The latest observed PR #1606 workflow snapshot for head
`cbe904d6a4b6158aa183a425fde4abbd984ae8ec` was still queued/pending. No
exact-head green CI result is established by this review.


### Owner-memory production composition review — 19 December 2026

A deeper patch-level review of historical PR #1599 found that its useful durable
PostgreSQL coordinator is not sufficient to enable memory in strict production:

- The proposed launcher constructs the coordinator only under
  `if not strict_mode`; strict production leaves the consent store and
  coordinator unset.
- The proposed API runtime rejects memory context, consent, coordinator and
  learning dependencies whenever `require_central_authorization=True`. Thus
  the PR's own strict-mode branch still cannot use durable memory.
- The coordinator constructor runs `_migrate()` and issues DDL. Production
  schema changes must be separated from runtime pool construction and applied
  through the registered, owner-controlled migration path with least-privilege
  application roles.
- The owner-memory coordinator is a separate fencing domain from the canonical
  conversation store. A memory lease alone is not proof of atomic exclusion
  with conversation writes or account erasure. The cross-resource admission
  contract must be explicit and tested before composition.
- Windows destructive cleanup currently fails closed for existing namespaces;
  same-UID namespace mutation also remains an explicit threat-model boundary.

A detailed review was posted to PR #1599 (comment 7867256762). The PR remains
draft. Required sequence: migration/bootstrap separation; strict-mode
authenticated memory adapters bound to the same principal/gateway/policy;
cross-resource erasure/fence proof; cross-platform cleanup; exact-head CI.
No wholesale port is authorized by this review.

The latest queried #1606 push workflow snapshot for head
`ea806463c651fc59ddc4bb8f02a304c4add690eb` showed successful workflow-engine
safety, durable workflow-store, and authentication/login-abuse checks. The
quality matrix, execution-evidence staging, dependency audit, consent-aware
learning and inference-payload encryption workflows remained queued/pending.
This is partial evidence only, not a full green release gate.


### Exact-head CI and memory-lineage refresh — 19 December 2026, 16:45 UTC+4

Reviewed push-triggered workflows for integration commit
`ea806463c651fc59ddc4bb8f02a304c4add690eb`.

- Successful workflows: workflow engine safety (`50488605215`), durable
  workflow store (`50488605198`), authentication/login-abuse regressions
  (`50488605180`).
- Cancelled workflows: Yuki quality gates (`50488605266`), execution evidence
  staging (`50488605172`), dependency manifest audit (`50488605179`),
  consent-aware learning (`50488605164`), inference payload encryption
  (`50488605171`). The quality-gate job listing shows only a subset completed;
  most platform/unit-test matrix jobs were cancelled. Cancellation is neither
  a pass nor a demonstrated test failure. Exact-head full CI is not green.

A patch-level re-review of #1599's proposed memory integration found a second
reason not to cherry-pick it wholesale:

- Its launcher constructs the PostgreSQL owner coordinator only in non-strict
  mode, and only when a separate coordinator DSN is present. It removes the
  local JSON consent fallback, which is safer for multi-worker web use, but
  leaves strict production with memory consent/context unset.
- Its runtime patch explicitly rejects memory context, consent store, owner
  coordinator and learning service whenever central authorization is enabled.
  Therefore the proposed branch does not deliver authenticated production
  memory even after its launcher changes.
- The coordinator currently performs schema DDL from its constructor. This
  conflicts with the current explicit operator-controlled migration design
  unless schema provisioning is split from runtime pool creation and all
  required tables/indexes are added to the registered migration manifest.
- Its coordinator uses a separate owner-operation state/fence domain. The
  current conversation store's exact shared fence is already required for
  OAuth erasure. A memory-only lease is not proof of atomic exclusion across
  conversation writes, memory files, learning events and account erasure.
- The current `OwnerMemoryService` exposes a `work_fence_store` seam, but
  does not yet receive it from the canonical launcher. The implementation
  must use the same durable owner-operation admission contract across every
  resource-owning boundary, with the erasure path holding the fence through
  destructive cleanup.

Next implementation gate: define one host-owned durable owner-operation
contract and its migration/role model first; then compose authenticated
memory consent and CRUD/context APIs against the authenticated principal and
that exact fence. Add canonical launcher/API tests for cross-process owner
isolation, consent revocation, context-read races, erasure races, restart
recovery, pool shutdown and migration privilege separation. Until those pass,
strict production memory remains unavailable rather than silently falling
back to process-local consent. No historical PR is merged by this update.


### Provider-health and OAuth-local-erasure reconciliation — 19 December 2026

A second patch-level pass over historical #1578 and #1600 compared their
candidate changes with the current integration branch.

**#1578 provider-health/specialist capabilities already present in integration:**

- `automation/provider_health.py` already uses a connection context manager,
  applies SQLite busy timeout and FULL synchronous mode, and closes each
  connection deterministically.
- `providers/runtime_manager.py` already exposes a selected-provider adapter
  that follows administrator provider switches rather than pinning a provider
  snapshot at worker startup.
- `automation/specialist_worker.py` already contains the dynamic provider
  observation hooks and bounded worker lifecycle primitives from the newer
  specialist lineage.
- Therefore these portions should not be cherry-picked again. Remaining #1578
  work must be compared by exact file/blob and host composition, especially
  provider-health supervisor startup/stop ordering, deployment lifecycle,
  health API exposure, and integration tests. The branch remains too divergent
  for wholesale merge.

**#1600 local OAuth cleanup remains distinct from remote revocation:**

- #1600 adds owner-scoped transactional `delete_owner` methods to the OAuth
  metadata registry and encrypted credential vault, plus rollback and
  cross-owner isolation tests.
- The current integration already has `OAuthErasureService` for remote
  revocation receipts, fencing and local cleanup orchestration, but the
  candidate owner-wide deletion methods are not present as the same API
  surface. They must not be added as unguarded convenience deletes: the final
  API must be callable only inside the matching durable owner-erasure fence,
  preserve retry/recovery semantics, and ensure local deletion cannot run
  before required remote revocation outcomes are resolved.
- The vault stores encrypted tokens through a host-supplied AEAD cipher and a
  distinct HMAC key; key inventory/cryptographic destruction evidence is a
  separate concern from deleting ciphertext rows. Tests must cover both
  local row deletion and key lifecycle semantics without claiming remote
  grants were revoked by local deletion.

Exact-head workflow refresh for documentation commit
`f4439165b05ee28214b0a29ee536b8db38888533`: workflow engine safety and
dependency manifest audit completed successfully. The other six workflows
were queued at the time of inspection; no complete quality-gate result was
available. No merge was performed.


### Correction — OAuth owner-wide deletion API already integrated

A deeper read of the current `core/oauth_erasure_service.py` and its callers
corrects the preliminary #1600 comparison above: the current integration
already calls request-bound `vault.delete_owner(owner_id, request_id)` and
`registry.delete_owner(owner_id, request_id)` methods. These are stronger than
the simpler historical #1600 patch, which proposed unbound owner-wide deletes.
The current service first requires the matching conversation-store work fence,
persists request-specific tombstones in both stores, captures key references,
requires confirmed remote revocation receipts for every known account, deletes
local credentials and metadata, verifies both stores are empty, and completes
both tombstones. The restart-recovery test reconstructs the stores and verifies
the confirmed provider revocation is not repeated. Therefore #1600's basic
`delete_owner` methods and tests are superseded by the request-bound
implementation already on this integration branch; do not cherry-pick them.

The remaining #1600 review is limited to any unique key-destruction evidence,
registry/vault hardening or tests not covered by current request-bound erasure
and recovery contracts. The local OAuth path is not a substitute for the
separate owner-memory durable consent/fence integration gap.


### Strict-mode memory wiring and exact-head validation — 19 December 2026

The canonical runtime path was re-read at the implementation boundary:

- `build_conversation_runtime` constructs `OwnerMemoryService` only when a
  consent store is explicitly supplied, then binds that service to the exact
  `application.store` owner-work fence. The memory context factory is wired
  into the conversation application and the authenticated memory API receives
  the same service/consent object.
- The canonical `create_app` launcher intentionally creates the JSON
  `MemoryConsentStore`, encrypted owner memory context and local learning
  service only when strict mode is off. Strict mode passes none of them.
  Thus the immediate gap is not a missing memory CRUD API: it is the absence
  of a trusted production consent adapter, secure key-management composition,
  and an owner-operation fence with semantics proven across all participating
  resources.
- `PostgresMemoryConsentStore` from #1599 delegates consent transitions to a
  separate PostgreSQL owner coordinator. It cannot be enabled by simply
  passing it into the current runtime: its coordinator is not the exact
  `application.store` used by conversation writes, and its constructor
  performs schema DDL outside the registered migration runner. Do not enable
  strict memory until the shared-fence contract and migration ownership are
  reconciled.
- Memory CRUD and model-context reads already use the `OwnerMemoryService`
  work guard when one is injected; the service is bound to the conversation
  store after application construction. Erasure additionally requires the
  matching request ID and durable owner fence, and writes a tombstone before
  key/file cleanup. The host composition must preserve this order and provide
  a cross-process guard, not merely a local mutex.

**Required implementation sequence:** (1) define the durable owner-operation
protocol and its linearization boundary; (2) move all schema DDL into numbered,
checksummed migrations and separate migration-owner/runtime DB roles; (3)
provide a production consent adapter whose transition and context-read gate
share the same owner generation; (4) inject the trusted adapter and key
provider through `create_app` and runtime with strict type/identity checks;
(5) ensure account erasure fences/drains memory and learning operations before
deleting memory keys/files and recording tombstones; (6) add canonical ASGI
tests for authenticated owner isolation, consent-off/on/revoke races,
cross-process admission, concurrent erasure, restart recovery, audit failure,
and resource shutdown. Keep strict production memory disabled until this
sequence passes.

For commit `584bd40db3b58e5597f75352d101c7b1226c45eb`, current push workflow
observations: dependency manifest audit succeeded; workflow-engine safety
succeeded; durable workflow-store test was in progress; one Python 3.12
installed-CLI matrix job succeeded; one authentication job succeeded while
its Windows matrix sibling remained queued. The quality-gate matrix was
mostly queued, with the macOS Python 3.12 installed-CLI job successful.
Consent-aware learning, inference payload security and execution-evidence
workflows were queued. This is partial evidence only, not a complete green
CI run.


### Owner-operation contract implementation slice — 19 December 2026

The integration branch now contains a typed contract layer:

- `core/owner_operation_protocol.py` defines immutable `OwnerOperationLease`
  and `OwnerErasureFence` values plus a runtime-checkable
  `OwnerOperationCoordinator` protocol.
- Lease construction rejects blank identities/purposes, Boolean or negative
  generations, non-positive/non-finite expiries, NaN, and Infinity.
- Fence construction accepts only positive generations and the explicit
  `fencing` or `erased` states.
- `tests/test_owner_operation_protocol.py` covers valid values and malformed
  metadata, including Boolean-as-integer and non-finite expiry edge cases.
- `docs/engineering/OWNER_OPERATION_PROTOCOL.md` defines the required
  linearization, resource commit-boundary validation, consent/context lease,
  erasure drain, restart, migration-role, and acceptance-test contract.

This is deliberately a **contract-only implementation slice**. No concrete
durable coordinator is present in this branch yet, and the current
`ConversationStore.owner_work_fences` remains its own SQLite transaction
boundary. Do not describe the protocol as a completed shared-fence runtime,
and do not enable strict production memory from this interface alone.

Commits: `97c636d` (protocol types), `6898a35` (lease validation hardening),
`5dd4907` (contract tests).

At commit `5dd49070b223fbe9b4afe21cd6a665d920281e54`, CI was still queued or
pending: durable workflow-store tests, workflow-engine safety tests, quality
gate matrix, dependency audit, authentication matrix, and inference-payload
security matrix. One macOS inference-security job was in progress. No complete
green result was available at audit time.


### Expanded historical PR inventory — 19 December 2026

A fresh changed-file inventory was taken for #1599, #1498, #1578, #1600 and
#1609. These are capability inventories, not a recommendation to merge the
branches wholesale.

**#1498 — broad application/specialist capability lineage.** Its changed-file
set includes substantial subsystems that need per-file lineage checks:
- Agent orchestration, plan/result validation, specialist catalog and
  deployment/activation/health.
- Worker fleet/process management, task ownership, local and desktop workers,
  event inbox/dispatch and workflow persistence.
- Approval-gated skill catalogs/routing, external skill discovery and
  authenticated tool gateways.
- Brain/provider setup, provider health/readiness, remote inference supervisors,
  model registry and desktop/web interfaces.
- Knowledge repository/retrieval/source verification and training-dataset
  evaluation receipts.
- Memory, consent, learning experience/insight, and evolution-candidate
  evaluation.

This branch is highly divergent and contains many files that have since been
reworked on newer branches. Treat each capability as a candidate only after
checking current file/blob identity, dependency contracts, security gates and
tests. The existing integration already includes selected shared-runtime,
resource-lifecycle, specialist, workflow and learning pieces; do not duplicate
them.

**#1578 — provider health and specialist hosted control plane.** Its unique
inventory includes provider health, specialist tool audit, local worker
runtime, provider adapters, auth and desktop wiring. Prior patch review found
some core connection-lifecycle and dynamic-provider-selection fixes already
present. Remaining work is to compare supervisor startup/shutdown ordering,
deployment lifecycle, API exposure and cross-platform tests at exact file
level. No wholesale cherry-pick.

**#1599 — production memory/security and storage operations.** Beyond the
PostgreSQL owner coordinator, this PR contains memory conflict/correction,
semantic retrieval metrics, storage composition/routing/health, authorization
audit maintenance, worker supervision and strict production bootstrap. The
coordinator and consent store cannot be enabled independently of the canonical
runtime's SQLite fence. Each other subsystem requires a separate integration
review and production-role/migration analysis.

**#1600 — OAuth erasure.** Basic owner-wide deletion adapters are superseded by
the request-bound vault/registry deletion already integrated. Review only
unique key-destruction evidence and additional hardening/tests.

**#1609 — learning strategy advisor.** Its unique changed-file inventory is
the historical advisor regression suite; eight relevant tests have already
been selectively ported into the integration branch. Keep the old branch
unmerged.

**Next review order:** (1) #1599 storage-health and authorization-audit
maintenance, (2) #1578 hosted specialist supervisor/deployment composition,
(3) #1498 event/worker fleet and knowledge repository capability lineage,
(4) #1599 memory conflict/correction and semantic retrieval, (5) #1498
evaluation/evolution candidates. Each port needs canonical runtime wiring,
owner isolation, explicit approvals, bounded resource use, restart behavior,
and CI evidence—not just copied source files.

## 2026-12-19 follow-up: selective memory conflict primitives

Historical PR #1599's pure structured-memory conflict utilities have now been
selectively ported to the integration branch:

- `core/memory_conflicts.py` and `tests/test_memory_conflicts.py`: bounded,
  deterministic, Unicode-normalized contradiction detection. It never selects
  a winning claim or mutates source claims.
- `core/memory_conflict_resolution.py` and
  `tests/test_memory_conflict_resolution.py`: builds a resolution record only
  after explicit owner confirmation and exact reviewed claim-pair validation.

These are **not yet a production memory feature**. They are not wired to
`OwnerMemoryService`, authenticated memory APIs, durable append-only
resolution storage, or the shared owner-operation fence. Do not expose
resolution writes or claim the conflict workflow is complete until those
integrations and cross-process erasure/consent race tests are implemented.

The authorization-audit maintenance hardening was also selectively ported:
unchanged heads are not republished, same-position hash mismatches fail closed,
and post-publish verification requires the exact persisted event ID/hash.

## 2026-12-19 follow-up: local semantic memory retrieval

Selective capability recovery from historical PR #1599:

- `core/semantic_memory.py` provides bounded hybrid lexical/semantic reranking
  behind an injected embedding-provider protocol. It rejects providers that
  are not explicitly local and network-disabled, validates finite normalized
  vectors and dimensions, rejects duplicate candidate IDs, and preserves
  provenance metadata.
- `evaluation/memory_retrieval_metrics.py` provides deterministic
  precision@k, recall@k, reciprocal-rank and binary nDCG@k metrics.
- Regression tests cover local-provider enforcement, invalid vectors,
  deterministic ties, provenance preservation and metric edge cases.

This is a retrieval primitive, **not yet wired into OwnerMemoryService or the
canonical runtime**. No embeddings are persisted and no model is bundled.
Production enablement still requires a trusted local embedding implementation,
owner-consent gating, bounded resource budgets, erasure-aware vector lifecycle,
and evaluation against synthetic/non-sensitive fixtures. Lexical retrieval
must remain the fallback when no approved local provider is configured.

## Historical PR #1578 reconciliation

A fresh comparison of the historical provider-health and specialist-worker
changes against this integration head found that the key lifecycle improvements
are already present; they should not be cherry-picked a second time:

- `automation/provider_health.py` already uses a connection context manager,
  applies SQLite busy timeout and FULL synchronous mode, and closes each
  connection deterministically.
- `automation/specialist_worker.py` already includes live probe hooks,
  selected-provider identity resolution, per-attempt provider attribution,
  provider-context reset hooks and fail-closed telemetry handling.
- `automation/local_worker_runtime.py` already composes provider health
  storage with provider-backed specialist handlers.

The remaining #1578 reconciliation is not a missing-file port. It is a
canonical-runtime/deployment audit: prove provider-health store ownership and
shutdown ordering across the worker host, verify live probe identity cannot
drift between probe and generation, and add end-to-end lifecycle coverage to
the canonical launcher. Keep any provider-health/specialist activation disabled
where those trusted host dependencies are absent.


### Semantic memory integration — 19 December 2026

The optional semantic reranker is now connected to the encrypted owner-memory
context adapter on this branch. `OwnerMemoryService` accepts an optional
owner-scoped embedding-provider factory. It resolves that provider only after
the owner memory-context consent check succeeds, and only after bounded lexical
retrieval has produced candidates. Semantic ranking can reorder or filter those
candidates; it cannot introduce records outside the lexical candidate set.
Provider errors preserve the lexical results. The provider contract still
requires explicit local-only and network-disabled declarations, and vectors
remain transient.

A focused regression file covers semantic ranking on the encrypted owner path,
provider non-resolution while consent is disabled, lexical fallback on provider
failure, and provider-factory validation. The source and test commits are on
the current integration PR; exact-head CI is queued/pending at the time of this
entry. This is not a claim that a local embedding model has been selected,
licensed, benchmarked, or enabled in a production deployment.

The #1599 source branch was rechecked. Its PostgreSQL coordinator, PostgreSQL
consent adapter, operation/context lease APIs, and context-use scope are not
present as a complete canonical host composition on #1606. The coordinator
currently performs schema creation from its constructor and uses a separate
generation/lease authority from the conversation store's SQLite owner-work
fence. Do not copy or activate those files independently. The next safe design
step is a migration-managed, single authoritative cross-process owner-operation
contract whose identity and commit validation are enforced by memory, learning,
Knowledge, OAuth and artifact resource adapters. A model-context lease must
remain valid through the complete model use, not just the initial memory read.

The historical #1599 storage-health modules and tests also remain candidates
for subsystem-by-subsystem review; their presence on an old branch does not
establish that they fit the current runtime lifecycle or database ownership.


#### Canonical runtime wiring follow-up

The owner-context adapter now performs the optional semantic rerank on the actual OwnerMemoryService.context_for_owner() path. The host can inject the owner-scoped local embedder factory through api.launcher.create_app(); the canonical runtime forwards it into OwnerMemoryService. Runtime composition rejects the factory unless an explicit owner consent store is also supplied. No embedding model is selected, downloaded, or enabled by default, and strict production mode continues to reject the current memory surface until its shared owner-operation and authenticated consent contracts are complete.

The owner file lock is retained during local embedding so memory erasure cannot remove the encrypted namespace mid-read, while the SQLite owner-work guard is released immediately after the bounded candidate read. This avoids holding a database write transaction during model inference. It does not yet provide a durable context-use lease through the subsequent answer generation; that cross-resource lease remains a production gate and is not represented as solved.

Runtime and launcher regression tests now assert provider-factory forwarding, explicit-consent requirements, and service composition. These tests are committed but have not been locally executed; exact-head GitHub CI remains the validation source.


#### Semantic recall correction

The semantic path now reads a bounded snapshot of up to 128 recent entries after owner consent and erasure checks, rather than reranking only lexical matches. This permits recall when the query and memory share no lexical token. The lexical result set is still used as a relevance signal and as the fail-safe fallback. The snapshot is transient and vectors are not persisted. Provider construction, candidate validation, and ranking failures all fall back to lexical results. This is still opt-in and requires a trusted host-supplied provider declaring local-only and network-disabled behavior; provider declarations are a contract, not a sandbox or proof of non-networking. Production rollout still requires a concrete model, latency/memory benchmarks, quality evaluation, and a stronger execution boundary for untrusted model packages.

The initial semantic candidate cap is 128 recent memories per context request to bound sequential embedding work. It is a conservative engineering default, not a measured optimum; tune it only after benchmarking local provider latency and retrieval recall, or after adding a validated batch-embedding interface.


#### Historical PR reconciliation update — specialist and memory lineages

- PR #1578 was re-compared file-by-file against the active integration branch. Its provider-health store, live provider probes, selected-provider adapter, dynamic provider attribution, and specialist worker lease-heartbeat concepts are substantially represented in the current branch. The current worker implementation has additional owner identity, workload credential, activation-generation, and lease-generation checks, so the historical worker file must not replace it wholesale. Remaining #1578 work is limited to any exact missing regression or operational wiring demonstrated by a focused comparison; no wholesale merge is justified.
- PR #1599 remains a source of useful owner-operation and context-drain primitives, but its PostgreSQL coordinator is not yet the canonical owner authority for the conversation store, encrypted memory files, and learning/event stores. It currently owns schema initialization in its constructor and exposes separate operation/context lease domains. Do not inject it as a parallel authority or enable production memory until migrations are separated from runtime roles and all resource boundaries validate the same owner generation.
- The active #1606 semantic retrieval path now evaluates a bounded set of up to 128 recent owner-approved memory records, not only lexical matches. New regression coverage checks lexical fallback on embedding failure and bounded candidate snapshots. Exact-head CI remains the acceptance gate; no local execution or green CI is claimed.

The semantic snapshot regression suite was extended to assert owner isolation (Alice's candidate snapshot does not include Bob's records) and strict candidate-limit validation, including rejection of booleans and out-of-range values. These tests are committed but remain subject to exact-head CI.

A further semantic-memory regression now asserts that the candidate snapshot returns only the explicit metadata allowlist (`id`, category/provenance, timestamps, confidence/correction history, and text when present). Synthetic secret/token fields are excluded. This guards against accidental expansion of the model-facing retrieval payload when storage records gain internal fields. The test is committed but not locally executed; CI remains the validation gate.


#### PR #1498 focused capability recovery — skill routing

A fresh three-way comparison confirms PR #1498 is heavily divergent (828 commits ahead and 1,711 behind the active integration branch at the comparison point); wholesale merge is unsafe. The audit identified a genuinely absent, low-risk capability: deterministic advisory skill routing (skills/routing.py, skills/routes.json, and tests/test_skill_routing.py). These files were selectively restored. The router validates a bounded versioned JSON route map, rejects duplicate keys/non-finite values and malformed entries, filters against caller-supplied available skill names, and returns deterministic suggestions only. It never invokes a skill or grants authorization. pyproject.toml now includes skills/routes.json as package data so the default router also works from an installed distribution.

Other PR #1498 capabilities such as core/external_skill_catalog.py, core/execution_gate_docker_lifecycle.py, automation/worker_process_manager.py, automation/evolution_manager.py, voice/desktop_wakeword.py, and learning/experience_store.py are already present on the active branch; they were not duplicated. The historical evaluation/evolution_candidates.py registry remains absent. It is intentionally not copied in this batch: its constructor performs schema DDL and its owner/reviewer IDs are caller-supplied labels rather than authenticated principals. It needs migration-runner separation and authenticated owner-operation fencing before canonical runtime integration.

The restored advisory router received an additional input-hardening pass: `available_skills` must now be a non-string iterable of valid skill identifiers. Strings/bytes, malformed names, and non-iterable inputs fail with a stable `ValueError` instead of being interpreted as character sets or leaking an incidental `TypeError`. Regression tests cover malformed collections. Routing remains suggestion-only; the authoritative registry and guarded invocation runtime retain execution control.

The advisory router's availability input is now bounded during iteration (maximum 256 identifiers) rather than materialized without limit. This also handles iterators that fail partway through and normalizes their exceptions without leaking iterator-specific error details. Regression coverage includes oversized generators and failing iterators. This is a resource-exhaustion hardening measure for callers that provide dynamic skill registries.


### PR #1599 owner-operation coordinator re-audit

A focused source review confirms PR #1599 contains useful PostgreSQL owner-generation leases, protected-operation row locks, a separate context-use gate and renewable context leases, consent transitions with an audit-chain append, and concurrency/restart tests. It is still not safe to transplant wholesale: the coordinator constructor opens a pool and performs schema DDL/migrations, while the active integration branch's `ConversationStore` remains the fence used by conversation and selected resource adapters. The PostgreSQL coordinator would create a second owner authority unless all resource boundaries move together. Its context lease-loss signal must also be enforced by the generation caller through response delivery; lease renewal alone does not cancel a model response. See `docs/engineering/OWNER_MEMORY_PRODUCTION_COMPOSITION.md` for the required lifecycle and acceptance gates. Strict production memory remains disabled until a single authority, migration-role separation and end-to-end context lease enforcement are implemented.

### Historical PR status refresh

As checked during this audit, PRs #1498, #1578, #1599, #1600, #1608, #1609 and #1610 are all still open draft PRs and none is merged. Their changed files remain capability sources only; integration continues selectively after dependency, authorization, lifecycle and exact-head CI review.


### Owner-memory facade semantic retrieval alignment

The explicit owner-bound memory facade (`OwnerMemoryStoreAdapter.context_entries`) previously reranked only lexical hits and invoked the optional embedding provider while holding the SQLite owner-work guard. That differed from the conversation context adapter and meant callers through the facade could not recall semantically relevant memories without keyword overlap. It now snapshots the bounded approved candidate set (128 records) under the owner-work guard, releases that transaction before local embedding, retains the cross-process owner lock for the read lifecycle, and falls back to lexical results on provider failure. Added a regression test for semantic recall through the facade. This does not solve the separately documented need for a durable context-use lease held through generation and response delivery.

## 19 December — generation-bound memory context audit

A focused source trace across `core/conversation_service.py`,
`core/owner_memory_service.py`, `api/conversations.py`, and
`core/owner_operation_protocol.py` confirms a remaining lifecycle gap:

- The conversation service obtains an owner memory adapter and calls
  `build_memory_context_system_text()` before appending the user message.
- The adapter's `context_entries()` method holds the owner file lock while it
  reads and optionally semantically ranks memory, then returns a plain list.
- That lock is released before `agent_loop.run()` starts. The generated
  `system_text` can therefore continue influencing a model request after the
  memory adapter's read critical section has ended.
- The conversation-generation lease is a different lease: it protects
  conversation generation ownership, not memory consent or memory erasure.
  Its loss check prevents persisting a stale generation result, but it is not
  a context-use lease and does not prove that consent remained valid throughout
  generation.
- The owner-operation protocol already defines a coordinator lease contract,
  but the canonical conversation composition does not yet acquire and hold a
  context-purpose lease through model execution and response delivery.

This is a source-verified integration blocker, not a claim that an exploit has
been demonstrated. Until the shared authority is composed, strict production
memory must remain disabled.

### Required implementation sequence

1. Extend the memory-context boundary to return a context-use handle alongside
   the bounded context snapshot. The handle must be bound to the authenticated
   owner, generation and purpose; callers must not be able to forge one.
2. Acquire the handle only after the conversation authorization, replay and
   idempotency checks. Recheck consent after admission.
3. Hold/renew it through the complete model execution and until the response
   is either safely delivered or discarded. A read-only context snapshot is
   still sensitive after it leaves the memory store.
4. On lease loss, consent withdrawal or erasure fencing, cancel generation and
   discard any result that may have been influenced by the protected context.
   Do not persist or stream a context-bearing answer after the lease is lost.
5. Release on every success, provider error, exception, cancellation, client
   disconnect and shutdown path. Make cleanup idempotent.
6. Add deterministic concurrency tests with barriers: withdrawal before
   admission, withdrawal during generation, erasure during generation, lease
   renewal failure, disconnect, provider failure, and restart with an expired
   lease. Assert that no protected response is delivered after invalidation.

### Parallel audit disposition

The same source inspection confirms that the current implementation has two
distinct coordination concepts—conversation-generation leases and
owner-memory file/SQLite guards. They must not be described as interchangeable.
The next code change should introduce the context-use handle at the memory /
conversation service seam, then wire cancellation and output suppression in
the API streaming path. A documentation-only adapter or a process-local lock
would not close this lifecycle gap.

## 19 December — PR #1595 consent-aware learning reconciliation

Compared PR #1595 against the active integration branch. The historical PR is
still open/draft and is substantially divergent (186 commits ahead, 591 behind
in the GitHub compare result). Its changed-file inventory contains 41 paths,
including:

- `learning/preference_store.py` and preference API/integration tests;
- `automation/learning_reconciliation.py` and its supervisor;
- `automation/maintenance_lease.py`;
- changes to `learning/service.py`, `learning/experience_store.py`,
  `learning/consent.py` and the authenticated learning API;
- task-runtime/workflow-store integration and specialist/local-worker changes;
- lifecycle and offline-training documentation.

Disposition: do not merge or cherry-pick the PR as a unit. It changes shared
runtime and API files that have continued evolving on the integration branch.
The feature areas should be reconciled independently against the active
implementations, with particular attention to schema migration ownership,
consent revocation races, authenticated principal binding, replay/idempotency,
and whether reconciliation workers can mutate preferences after consent is
withdrawn.

The PR's learning model is a useful path toward adaptive behavior without
foundation-model retraining: explicit feedback and preference records can
change recommendations and task strategy selection. Such records are not
evidence that model weights are trained or that the system has AGI/ASI.
Preserve the distinction between observed task outcomes, user-confirmed
preferences, inferred insights and model-training datasets. Dataset export or
offline training must remain a separate, explicit consent and evaluation path.

### Generation/context boundary re-confirmation

The current conversation service passes the assembled memory context as
`system_text` into `agent_loop.run()`. The agent loop supports cooperative
cancellation between model turns and before guarded tool dispatch, but the
conversation service's current memory callback returns a plain context object;
there is no context-use lease object propagated into the generation lifecycle.
The API response path is synchronous at the conversation-service boundary.
Therefore a future context lease must cover both generation and any text-delta
streaming callback, not merely memory retrieval or final persistence. If the
lease is invalidated, already-emitted deltas cannot be recalled; the API must
either buffer context-dependent output until authorization is revalidated or
define a safe streaming revocation protocol that prevents further disclosure.

This is an implementation requirement derived from the current call chain,
not a claim that a complete streaming revocation protocol already exists.

## 19 December — PR #1595 reconciliation capability verification

Verified the active integration branch against historical PR #1595 by blob
SHA, not filename alone. The following five files are byte-identical on both
branches and therefore already integrated; no cherry-pick is needed:

- `automation/learning_reconciliation.py`
- `automation/learning_reconciliation_supervisor.py`
- `automation/maintenance_lease.py`
- `tests/test_learning_reconciliation_worker.py`
- `tests/test_learning_reconciliation_supervisor.py`

The active `automation/task_runtime.py` also contains
`reconcile_learning_events`. It authorizes each owner through the configured
reconciliation callback, reads a bounded per-owner event cursor, uses stable
source event IDs for idempotent learning writes, and advances the cursor only
after processing the selected event batch. The learning service independently
checks owner consent when recording signals. Consent-off events are skipped
rather than backfilled later.

Operational limitation: `SQLiteMaintenanceLeaseStore` currently creates its
`maintenance_leases` table in its constructor. That is convenient for local
composition but does not satisfy a production migration-runner / least-privilege
deployment model by itself. Before enabling the supervisor in a production
host, move schema creation into the registered migration process, give the
runtime role only the required DML permissions, and test lease acquisition,
renewal, expiry, fencing-generation monotonicity, multi-process contention,
and shutdown/restart behavior on the actual deployment filesystem.

The supervisor is explicitly started and its lease is SQLite-local; the module
documentation correctly warns that this is not distributed consensus and
must not be treated as a multi-host lock. Production deployment must either
pin the supervisor to one host/volume with reliable SQLite locking or replace
the lease backend with a reviewed distributed coordinator. Do not run one
supervisor per web worker without that deployment-level decision.

## 19 December — historical training-data capability restored selectively

Historical PR #1498 contained a standalone, dependency-free training JSONL
eligibility validator that was absent from the active integration branch.
Restored these three files without importing the historical self-evolution
registry or any training/execution runtime:

- `knowledge/training_dataset.py`
- `tests/test_training_dataset.py`
- `docs/YUKI_AGENT_TRAINING_DATASET_V1.md`

The validator bounds payload, line, record, and message sizes; rejects duplicate
JSON keys, non-finite numbers, unknown fields, duplicate record IDs, unsupported
roles, common credential patterns, and records lacking declared consent,
provenance, license approval, sanitization, redaction, or human review. It
normalizes records, hashes the normalized source and manifest, and deterministically
assigns related leakage groups to the same train/validation/test split.

This is an eligibility gate, not proof of legal consent, license rights, complete
PII detection, or safe training data. Human review and source evidence remain
mandatory. It does not export raw conversations, launch training, download
models, alter weights, merge adapters, or deploy models. No foundation-model
training is triggered by ordinary conversations.

The historical `evaluation/evolution_candidates.py` and its tests remain
unported. Inspection shows the registry performs SQLite schema creation in its
constructor and treats caller-supplied owner/reviewer identifiers as labels,
not authenticated principals. Its proposal/review/evaluation evidence model is
potentially useful, but it must be redesigned around host-authenticated
principal binding, the shared owner-operation fence, registered migrations,
least-privilege runtime access, and immutable evaluation receipts before
production integration. Do not copy the historical file wholesale.



## Specialist worker lease renewal reconciliation — 2026-12-19

Historical issue #558 was checked against the current integration source rather than treated as wholly missing. The bounded specialist worker already renews its task lease during synchronous handler execution through `TaskRuntime.renew_lease()`, binding renewal to the worker identity, compare-and-swap version, and exact lease generation. It serializes heartbeat state updates, stops and joins the heartbeat before completion, and refuses to publish output when renewal or ownership validation fails. Existing tests cover a long-running handler renewal and cancellation during a non-interruptible handler.

A missing negative-path regression was added in `tests/test_specialist_worker.py`: renewal is forced to fail while the handler is still executing; the handler's late output must not be recorded as a successful result, and the task must terminate as failed. This test was pushed on the existing #1606 integration branch in commit `c76ce9ed07047876097b6845641ef259c3fdd6b4`. Exact-head push workflow runs were queued at audit time; no test pass is claimed.

Issue #558 remains open pending exact-head CI and broader shutdown/expiry/recovery race evidence. Do not confuse this specialist-task heartbeat with the separate local-inference job issues #560, #561, and #562. Those concern a different claim protocol and require per-claim fencing, no automatic replay after expiry, and a monotonic wall-clock deadline; the specialist worker implementation is not evidence that the inference job path is fixed.


## Distributed inference worker PR lineage reconciliation — 2026-12-19

The historical inference stack was checked by dependency and API contract, not by PR title alone:

- #535 (persistent device job protocol) is merged into the historical `feature/distributed-model-placement` branch.
- #582 (bounded local Ollama worker with claim fencing), #581 (per-claim generation/token fencing), #583 (authenticated owner/device job API), #600 (local-worker claim credential forwarding), and #602 (fenced local-worker lease renewal) are also merged into that historical placement branch.
- #584 (remote transport fencing) is closed but unmerged. Its focused contract work must be checked before any remote worker is enabled.
- #538 remains open/draft and is not safe to merge wholesale. Its current branch contains an older `core/inference_jobs.py`/remote-client contract that does not consistently match the later fenced claim generation/token and renewal API. Earlier review comments already document the mismatch. Its 29-file scope also combines remote transport, GPU inventory, specialist memory, and evaluation capabilities; reconcile those independently.
- #560 (no automatic replay after lease expiry) and #561 (stale claim fencing) are addressed in the #581 historical implementation contract: expired claims are terminal/non-replayable, and renew/complete require the exact current claim credentials. This is not proof that the entire placement branch is integrated into the current conversation/application release line.
- #562 remains a separate acceptance gap: the local inference worker's provider/socket timeout is not by itself a strict monotonic end-to-end wall-clock deadline. The specialist-task heartbeat in #558 and the local-inference lease renewal in #602 are distinct mechanisms. Add an independently enforced execution deadline and deterministic deadline/renewal/cancellation tests before calling inference production-safe.
- #576 still requires a durable reservation-to-job saga/fence across placement, job claim, renewal, completion, cancellation and recovery. The historical resource reservation PR #574 is closed unmerged and explicitly not integrated with the inference lifecycle.

No historical inference branch was merged into this conversation integration branch during this audit. The correct next step is to reconcile the smallest compatible inference protocol slice onto the active release line, then layer local worker and API transport against the same exact fenced contract. Do not revive #538 wholesale or assume its historical merged ancestors are present in the current release branch.


## Inference lease expiry replay policy — 2026-12-19

Issue #560 exposed a concrete mismatch in the active inference job store: `claim_next()` previously returned expired running jobs to `queued` while their attempt count remained below a retry limit. This could silently execute a prompt again after the original provider call had an ambiguous outcome.

The current integration now makes the first expired running claim terminal with error code `worker_lease_expired_no_replay`, clears the lease expiry and token hash, and does not return that job to the claim queue. Tests were changed to assert terminal expiry, stale-token rejection, and repeated claim attempts cannot replay the job. Changes are in `core/inference_jobs.py` and `tests/test_inference_jobs.py` (commits `c39a834193025240eaadceac9d4cb85de34da3b9` and `6c310b59fdd89f595699c1112ee235d9e9858df4`).

This closes the automatic-replay defect only. It does not implement the separate monotonic end-to-end execution deadline or active claim renewal from #562, nor resource reservation coupling from #576. Explicit retry must create a new auditable job; no automatic retry is implied.


## Monotonic inference execution deadline — 2026-12-20

Issue #562 identified that a urllib socket-operation timeout is not an end-to-end inference deadline. The local worker now establishes a monotonic deadline immediately after claiming a job, bounds the configured execution window to remain inside the job lease, checks the deadline before and after model availability and generation, and rejects late provider output rather than persisting it. The Ollama availability probe and non-streaming chat adapter accept the absolute monotonic deadline, set the remaining timeout on each socket read, and read response bodies in bounded chunks with deadline checks between reads. Deadline expiry is persisted with stable error code `inference_deadline_exceeded`. A deterministic worker regression advances an injected monotonic clock during provider generation and verifies that late output is discarded.

Files changed: `automation/local_inference_worker.py`, `providers/ollama.py`, and `tests/test_local_inference_worker.py`.

This is a partial #562 correction, not closure of the issue. The inference job service still lacks authenticated lease renewal bound to the exact claim token/generation; the worker therefore does not yet have the full long-running lease-heartbeat guarantee. Streaming Ollama generation is not used by this worker and has not been given the same deadline-aware read path. Exact-head CI and transport-level tests remain required before treating the deadline behavior as production-verified.

## Exact-token inference lease renewal primitive — 2026-12-20

The active inference job service now exposes `renew_job_lease(device_token, job_id, lease_token=...)`. Renewal authenticates the paired device in the same SQLite transaction, hashes the supplied claim token, and updates expiry only when the job is still running, the current lease has not expired, the device binding matches, and the stored token hash matches. It returns false for stale/expired/wrong claim tokens and does not expose lease credentials in job serialization.

Regression tests cover successful renewal, stale token rejection, expired-lease rejection, and invalid device credentials. This is a protocol primitive only: the local worker does not yet run a renewal heartbeat, and resource reservation fencing from #576 is not integrated. Do not close #562 or #576 based on this change alone. Exact-head CI remains pending.


## 20 December — inference heartbeat integration design review

A follow-up source review of `automation/local_inference_worker.py`, `core/inference_jobs.py`, and issue #562 confirms that the exact-token `renew_job_lease` primitive is present but is not yet called by the local worker. The worker currently bounds inference to a monotonic deadline shorter than the configured lease; this reduces expiry exposure but does not satisfy the issue's long-running inference renewal requirement.

The next implementation must keep renewal bound to the claimed job ID and secret lease token, with a single bounded heartbeat per active inference. The heartbeat must stop and join on every provider success, provider exception, deadline, cancellation and worker shutdown path. Renewal exceptions and false returns must be treated as ownership loss. Because synchronous provider calls may not be interruptible, late provider output must be discarded and no completion attempt may be made after ownership loss. A heartbeat thread that cannot be joined within its shutdown bound must also fail closed.

A further race needs explicit treatment: stopping the heartbeat before completion leaves a small interval in which the claim can expire. Completion must remain fenced by the store's exact unexpired token check; the worker must not interpret a heartbeat success as a completion grant. Tests should use barriers and an injectable cadence to cover renewal success, false return, exception, completion racing expiry, cancellation and provider return after lease loss. The existing inference worker is synchronous and pull-based; keep concurrency bounded to one active provider call and one heartbeat thread per worker instance.

Issue #576 remains separate. No resource reservation ID or reservation fencing generation is currently bound to the inference job claim. Do not start provider execution until reservation validation is part of the same trusted lifecycle or a recoverable durable saga. Do not claim #562 or #576 closed from the presence of the renewal primitive alone.


## Historical reservation integration stack review — 20 December 2026

A deeper review of issue #576 comments and historical PRs #1084–#1088 found a more complete reservation-binding implementation than the earlier standalone PR #574. PR #574 is closed unmerged and its original branch depends on an obsolete cgroup/resource-placement stack (#569–#572); it must not be merged independently. PRs #1084, #1085, #1086, #1087 and #1088 form a later, still-open dependency chain that adds reservation-aware device revocation, explicit runtime composition, a lock-held reservation validation boundary, reservation ID/fencing-generation binding to inference jobs, and a durable cross-database saga for owner-facing reservation binding/cancellation/completion/recovery.

The #1088 design is materially stronger than simply copying the reservation service: it persists non-secret operation intent in the shared pairing/jobs database, then mutates a separate reservation ledger using a documented pairing/jobs DB → reservation ledger lock order. It acknowledges that two SQLite databases are not one distributed transaction. Recovery reconciles stale intents, preserves already-bound reservations, releases orphan reservations, handles cancellation/completion crash windows, invalidates reservations on device revocation, and never replays interrupted inference. The final PR #1088 branch also restores missing job-service methods and adds reservation-fenced renewal/completion semantics. Its latest inspected head is `9eec350b48be4ea1797a8f28be7fb1f108b47c52`; the stack remains open and unmerged, with no exact-head green CI evidence established in this audit.

Do not cherry-pick #1088 wholesale into the current #1606 branch. Its base is PR #1087's historical reservation-binding branch, which itself depends on #1086, #1085 and #1084; the active integration branch has since evolved its inference schema, encrypted payload handling, owner-erasure fences, launcher composition and authorization contracts. The correct next step is a compatibility map and narrow port of the lock-held reservation primitive plus durable operation-journal lifecycle, followed by API/runtime composition and exact-head crash/revocation tests. Keep dispatch disabled for any job without a validated active reservation. Issue #576 remains open until the whole lifecycle is integrated and tested.

The active #1606 branch now contains the local inference lease heartbeat work in commits `3aca8b7356bbfaf95451e7740bbc164abddbe6fe` and `13e76324f24770af8d729f51bf58f3316f94adc1`. The worker renews its exact job claim while provider operations are active, rejects output after renewal loss/shutdown, and preserves monotonic deadline checks. This advances issue #562 but does not close it: reservation renewal is not yet coupled to job renewal, in-flight provider cancellation is cooperative, and the new regression suite is awaiting exact-head CI.


## 20 December — local inference worker concurrency and heartbeat lifecycle hardening

The #562 heartbeat integration is now being hardened beyond the initial lease-renewal path. The worker module's previous documentation incorrectly stated that it created no threads; the active implementation uses one bounded daemon heartbeat thread per active provider operation. A non-blocking single-flight lock now prevents concurrent `run_once` calls on the same worker instance from claiming multiple jobs or creating overlapping provider/heartbeat activity. If a heartbeat thread cannot be joined within its bounded shutdown window, the worker instance is poisoned (shutdown is set) so it cannot claim another job while a renewal call may still be in flight. Renewal exceptions are treated identically to a false renewal result and must never disclose provider or database exception details.

Regression coverage is extended for renewal exceptions and concurrent callers. These tests are committed as source changes but have not been run locally in this session; exact-head CI is the validation authority. The worker remains pull-based and process-managed; this does not implement forcible cancellation of an in-flight synchronous Ollama socket operation. Resource-reservation fencing and coupled job/reservation renewal remain unimplemented until the historical #1084–#1088 saga is reconciled with the current encrypted-job and runtime contracts.


## 20 December — inference availability deadline regression

Added a deterministic worker regression proving that a slow model-availability probe cannot cross the monotonic execution deadline and then proceed into generation. The fake availability check advances the injected monotonic clock beyond the absolute deadline; the worker must fail the job with the stable `inference_deadline_exceeded` code and make zero generation calls. This complements the existing late-generation-result test and covers both provider stages. Source and test changes are committed; no local test execution is claimed.


## 20 December — Ollama streaming deadline enforcement

The non-streaming Ollama path already enforced the worker's absolute monotonic deadline, but `generate_chat_stream` did not accept or enforce one. Added an optional `deadline_monotonic` argument; each NDJSON read now recalculates remaining time and applies it to the underlying socket. Deadline-aware streaming fails closed if the transport does not expose a socket timeout control, and deadline expiry propagates as `TimeoutError` rather than being hidden inside a generic provider error. Added focused provider tests for socket timeout application and unsupported transports. These tests have been committed but not executed locally; exact-head CI is pending.


## 20 December — shutdown racing with inference claim

The local worker already checked shutdown before authorization/claim and before heartbeat/provider execution, but a shutdown occurring inside the claim call could still return a running job and continue into model setup. Added a post-claim shutdown fence: when shutdown has linearized before the claim returns, the worker does not invoke the provider or publish a result. The claim remains running and is retired by the existing no-automatic-replay lease-expiry policy. Added a deterministic regression test that triggers shutdown immediately after the claim store returns. This deliberately favors safety over immediate claim cleanup; no result can be published, and the claim is not replayed. Tests are committed but not run locally; exact-head CI is authoritative.


## 20 December — authenticated parallel specialist worker propagation

A focused audit of the existing specialist lease-renewal implementation found that `run_concurrently()` creates per-task worker instances but omitted the configured `workload_credential_provider` when constructing those children. In runtimes with workload credential verification enabled, the child constructor therefore rejects the configuration (and parallel authenticated execution cannot start). Propagated the trusted credential provider into each child and added a regression test using a verifier stub that validates task, lease generation, worker identity, audience and action scope across the parallel pool. The test asserts successful completion and that credentials are issued for the child worker identities. This is a targeted integration fix; no cryptographic verifier behavior is mocked in production code. Tests are committed but not executed locally; exact-head CI is authoritative.


## 20 December — non-streaming Ollama deadline regression coverage

The local inference worker invokes Ollama's non-streaming `generate_chat` path and passes its absolute monotonic deadline. The adapter already bounded the initial request and each response read, but the existing provider tests only exercised the streaming deadline path. Added focused regressions for the actual worker-facing non-streaming path: socket timeout is set from the remaining budget, a read that crosses the absolute deadline raises `TimeoutError`, and deadline-aware calls fail closed when the response transport does not expose socket timeout control. These tests add coverage rather than changing the already deadline-aware provider implementation. Not run locally; exact-head CI must verify.


## 20 December — reconcile inference no-replay and per-claim fencing issues

Re-audited the active integration branch against open issues #560 and #561 rather than relying on historical PR descriptions. The current `core/inference_jobs.py` implementation now terminally fails expired running jobs with `worker_lease_expired_no_replay` before selecting queued work; it does not requeue or automatically replay expired inference. Per-claim credentials are generated on successful claim, only the SHA-256 token hash is stored, the secret is returned only to the claiming worker, and renewal/completion require the exact token plus a live running lease. Public serialization strips the claim token. Existing `tests/test_inference_jobs.py` regressions cover terminal expiry/no replay, exact-token renewal, stale/expired/wrong-token renewal rejection, wrong-token completion, and cancellation invalidation. Evidence and remaining verification requirements were posted to #560 and #561; neither issue is closed pending exact-head CI and full reservation integration.

The same audit confirms #576 remains a real integration gap: the active inference job schema and claim path do not carry a reservation ID/fencing generation and do not validate or renew a resource reservation before provider execution. Historical #1084–#1088 must be reconciled as a compatible reservation saga/lock-held primitive; no wholesale cherry-pick or merge is safe. Evidence posted to #576.



## 20 December — reservation saga compatibility re-check against active inference protocol

Re-opened historical PR #1088 at its exact head `9eec350b48be4ea1797a8f28be7fb1f108b47c52` and compared its implementation surface with the current #1606 head `07e4457af88b12196a680d6ae9f0a3c203d64c7c`. The historical PR changes 12 files, including a 657-line expansion of `core/inference_jobs.py`, a 183-line reservation-service extension, a 165-line authenticated inference API extension, and more than 1,500 lines of inference-job regression coverage. The active #1606 inference job service remains a separate 350-line contract: its schema has no `reservation_id` or reservation fencing generation, its claim path selects queued work without reservation validation, and renewal/completion only fence the job claim token. This confirms #576 is not solved by the existing #560/#561 work.

The #1088 implementation adds a cross-database operation journal, idempotent reservation binding, fenced reservation renewal/release, and recovery for reserve/bind/cancel/complete/expiry/revocation crash windows. It relies on the historical pairing/jobs schema and transaction helpers, including pending device-revocation guards, and on the #1084–#1087 dependency stack. The current #1606 branch has since changed job encryption/migration, owner-erasure fencing, launcher composition, and API wrappers. A whole-file cherry-pick would overwrite current contracts and is rejected.

Compatibility port order is now explicit:
1. Reconcile the reservation schema and lock-held `renew_active_reservation`/`release_active_reservation` primitives against the active `DevicePairingService` database and transaction API.
2. Add reservation ID + fencing generation to the active encrypted inference-job migration without exposing reservation or claim secrets in public serialization.
3. Port the durable operation journal and binding/recovery operations with the documented jobs DB → reservation ledger lock order; do not describe this as a distributed transaction.
4. Add authenticated owner binding and worker-side validation before any provider availability/generation call.
5. Couple job-claim and reservation renewal; require both fences for completion; release idempotently on cancellation, terminal failure and expiry.
6. Integrate bounded startup/worker-poll recovery and device-revocation guards; fail closed on unresolved operations and never automatically replay inference.
7. Port crash-window, concurrent-worker, revocation, encrypted-payload and cross-platform tests; keep dispatch disabled for unbound jobs.

Historical PR #1088's previously inspected Windows Python 3.11 full-suite run had import errors and failures in device-revocation, reservation-watermark and owner-cancellation tests. The captured job log did not include actionable tracebacks, so root causes remain unproven. The exact #1088 head must have a fresh, fully green cross-platform run after those failures are diagnosed; its open/mergeable metadata is not validation evidence.

At the current #1606 head, exact-commit CI has returned successful results for durable workflow storage, workflow-engine safety, specialist manifest catalog, worker process manager, supervised lifecycle, provider-worker integration, worker service, event inbox, execution evidence staging, hosted specialist control plane, recovered evidence contracts, dependency audit, PostgreSQL migration manifest, engineering workflow and approved specialist activation. Specialist coordinator, canonical launcher/runtime composition, built-in authentication security and authorized read-only tool integration were still running; quality gates, owner-memory security, consent-aware learning, and several specialist/task-runtime checks were queued at the time of inspection. This is a partial matrix only, not a green release gate. No local tests or clean-install checks were run in this session.

No PR was created or merged. PR #1606 remains draft. Issue #576 remains open until the complete reservation-bound lifecycle above is integrated and validated.


## 20 December — active reservation dispatch gap verified in source

A second source-level check against #1606 head `4698fe6b2377791bba31cb008052ae0c8f121aa6` confirms the reservation gap is present in the live integration files, not only in issue metadata:

- `core/inference_jobs.py` has the encrypted job store and exact-token claim/renew/complete contract, but its schema and job model do not include a reservation ID or reservation fencing generation.
- `core/device_pairing.py` owns the shared pairing database and exposes `authenticate_device_in_transaction`; this is the natural trusted transaction boundary for device authentication and revocation serialization.
- `api/inference.py` composes the authenticated inference API with the pairing and job services only; it does not receive or validate a reservation service.
- `api/runtime.py` accepts paired-device and inference-job services as a matched pair, verifies encrypted job storage, and wraps the API. It does not compose a resource reservation ledger or saga reconciler.
- There is no active `core/device_resource_reservations.py` file at this head (the attempted exact-path read returned 404).

This means importing only the historical reservation ledger would still be unsafe: it would not prevent the current API/worker path from dispatching unbound jobs, nor provide crash-safe cross-database recovery. Do not add a decorative reservation table or a best-effort preflight check. The first code slice must introduce a trusted reservation-service interface and transaction/lock contract, then wire it into job creation/binding, claim, renewal, completion, cancellation, revocation and startup recovery as one compatible lifecycle. Until that lifecycle exists, #576 remains open and reservation-backed dispatch must not be described as implemented.

At this head, PR #1606 has 30 visible check runs: 29 queued and one in progress when checked; none had completed in the returned check-run page. The earlier run summary for the same SHA showed the broader matrix was still queued/pending. This is not a release pass. The PR remains open/draft and has not been merged.


## 20 December — historical #1088 Windows CI failure isolation

Re-fetched the complete Windows Python 3.11 job log for historical PR #1088 run `44981403094` / job `137082476092`. The job's setup, dependency installation, `pip check`, Python compilation, and both targeted inference regressions completed successfully. The broad `python -m unittest discover -s tests -v` step failed. This narrows the issue: the failure is in the full suite, not checkout, dependency installation, compilation, or the two targeted regression commands.

The full-suite output explicitly records:
- `test_owner_cancel_endpoint_releases_bound_reservation` — FAIL.
- `test_revocation_between_reserve_and_bind_cannot_leave_orphan_capacity` — ERROR.
- `test_revoked_device_cannot_claim_jobs_and_owner_cannot_revoke_another_device` — ERROR.
- Device-agent revocation tests `test_heartbeat_is_blocked_while_device_revocation_is_pending`, `test_legacy_cpu_cores_do_not_publish_capacity_without_opt_in`, `test_revocation_invalidates_active_reservations`, and `test_revocation_recovery_drains_more_than_one_batch` — ERROR.
- Reservation suite errors include owner/device capacity binding, owner-scoped authenticated capacity, idempotency binding, and deriving reservation owner from the authenticated session; heartbeat watermark tests also report FAIL.
- The unittest loader reports `test_device_pairing_revocation_locks` as an import ERROR, although the test file exists at the historical PR head and contains four revocation-lock tests.

The downloaded job log does not contain the unittest traceback / assertion-detail section for these entries. Therefore no root cause is assigned. Do not patch based only on test names. Required next evidence is the full traceback output for the failed full-suite step (or a rerun with `python -m unittest discover -s tests -p <test-file> -v` for each failing module), then repair the actual exception/assertion and rerun the full Windows matrix. The two targeted regression steps passing does not override the full-suite failure.

For the current #1606 head before this audit append, the exact-head pull-request workflow run list showed all 32 checks queued/pending (no completed conclusions in that run snapshot). Continue to gate release on the exact latest head; do not transfer success from historical PRs or earlier commits.


## 20 December — OAuth composition reconciliation and classified-cloud CI repair

### OAuth erasure composition (#1608)
Compared historical PR #1608's six-file delta against the active #1606 head. The active integration already contains the host-injected `OAuthErasureService` parameter and same-`ConversationStore` fence validation in `ConversationRuntime`, canonical launcher forwarding, opt-in account-erasure scheduler composition, and the associated runtime/launcher tests. The historical PR's documentation is also represented in the active security recovery guide. Do not replay these six changes as a duplicate port. PR #1608 remains a historical review item because its quality-gate run failed on Windows in `test_legacy_destination_table_migrates_writer_fence_digest`: temporary-directory cleanup received `WinError 32` because the SQLite database file was still held open. The source-level context manager closes its SQLite connection, so the remaining Windows handle source is not proven by this log; do not mask it with ignored cleanup errors.

### Classified cloud consent (#1610)
Historical CI on head `77af48d...` exposed a deterministic contract mismatch across macOS, Windows and Ubuntu: `HybridProvider.generate_for()` is deliberately local-only, but an old specialist-worker test still expected an allowlisted task to route to cloud. The same outdated expectation existed in `tests/test_hybrid_providers.py`, where a task allowlist was treated as sufficient cloud authorization. The classified provider implementation correctly requires a trusted authorization gateway, principal, policy revision and request-bound consent for cloud execution; an allowlist is not user consent.

Updated the existing #1610 branch `integration/classified-cloud-consent-dec19` (no new PR):
- `tests/test_specialist_worker.py`: renamed and corrected the compatibility test to assert that ordinary specialist handlers remain local and never call the cloud provider without request-bound consent.
- `tests/test_hybrid_providers.py`: corrected `generate_for` expectations to local-only and changed the unavailable-provider test to exercise the classified route's fail-closed behavior.

Commits:
- `43121fb224306fb919578737c8cd1400b981e8df`
- `e2dd9be8dca34f2da0435a26713b28c65e39f43e`

The push triggered a fresh CI run on #1610 head `e2dd9be...` (including the Yuki quality gates). At the time of this audit, the run had just queued; no passing result is claimed. PR #1611's branch contains the same corrected specialist compatibility test but is now behind the updated #1610 base and needs a controlled branch reconciliation before merge. Cloud routing remains disabled unless the trusted host composition and per-request authorization are present.


## 20 December — refresh of stacked cloud-consent CI and Windows erasure-artifact failure

### Stacked cloud-consent runtime PR (#1611)

Re-fetched workflow run `50492783078` for PR #1611's source head `64bc2f142bae59b8b5870b1926bf0775e6a196e0`. The Actions merge ref checked out by that run was `95c8599f8549488f849e645e62a72e5c20871587`, explicitly merging the #1611 source into the older #1610 base `77af48dda753355d86f23ae5e031ed495b815a37`. That base predates the two #1610 compatibility-test corrections now present at `e2dd9be8dca34f2da0435a26713b28c65e39f43e`. The run's unit-test output includes obsolete `test_hybrid_providers.py` expectations that treated the compatibility `generate_for()` path and task allowlist as sufficient for cloud routing. The corrected #1610 tests now require that compatibility path to remain local absent request-bound authorization. This is a stale stacked-branch validation result, not evidence that the corrected #1610 head fails. #1611 still needs its merge base refreshed and a new exact-merge-ref matrix; do not merge from the stale run.

The same #1611 quality-gate run contains a separate Windows Python 3.11 full-suite failure in `test_legacy_destination_table_migrates_writer_fence_digest`. The test's temporary `legacy-artifacts.sqlite3` file could not be unlinked during `TemporaryDirectory` cleanup (`WinError 32`). The current registry opens SQLite through a context-managed connection whose `finally` closes the handle, and the test explicitly uses `contextlib.closing` for its setup/read connections. The log proves a lingering Windows file handle but does not identify its owner. Do not suppress cleanup errors or add retry loops without a reproducer; isolate the handle lifetime and rerun the focused test on Windows.

### Current integration CI snapshot

PR #1606 was refreshed to head `20ad639c61c3110373ab69935bbe5ddbbb17e1c2`. The returned exact-commit workflow list contains completed successes for workflow-store, workflow safety, dependency audit, event inbox, execution evidence, hosted specialist control plane, supervised agent lifecycle, approved activation, manifest catalog and engineering workflow. Several other matrix entries were cancelled, including quality gates, canonical runtime composition, owner-memory security and learning regressions. This is not a complete green matrix. No local tests or clean-install run were performed in this review.

### Reservation lifecycle remains the next integrated code priority

Rechecked the live #1606 API/runtime composition and historical #1088 changed-file inventory. The active API/runtime still composes pairing and encrypted inference jobs without a reservation service or reservation saga. Historical #1088 provides the missing service/API/test surfaces, but its implementation is coupled to its old pairing/jobs schema and revocation transactions. The compatibility sequence already documented above remains required; do not transplant the historical files wholesale or allow provider dispatch for unbound jobs.


## 20 December — reservation lineage compatibility review and refreshed consent CI

### Reservation implementation lineage

Compared the current integration head with the historical reservation integration branches `feat/resource-reservation-core-integration`, `feat/reservation-pairing-lock-integration-20261121`, and `fix/reservation-revocation-api-integration-20261121`.

The active branch still has no `core/device_resource_reservations.py`. The newer historical reservation branch adds a reservation ledger, authenticated device-capacity publication, monotonic source-sequence watermarks, idempotent reservation creation, token-hash validation, fencing tokens, lease renewal/release, and revocation-aware transitions. It also adds an API binding route and reservation-specific tests.

However, these branches are not safe cherry-pick candidates:
- The reservation branches are deeply divergent from the current integration history (the compare endpoint reports over two thousand commits of divergence).
- Their `DevicePairingService` adds `with_authenticated_device` and `with_active_device` transaction callbacks. The current integration instead exposes `authenticate_device_in_transaction` and `owns_active_device_in_transaction`, with the pairing/jobs database serving as the current transaction authority.
- Their inference-job schema is an older plaintext payload design; current `core/inference_jobs.py` encrypts payloads and has its own exact-token lease fences.
- Their API composition does not include the current conversation runtime, owner-erasure fence, and canonical launcher composition.
- The reservation ledger is a second SQLite database. A correct integration needs a durable operation journal and explicit lock order, not an assumption of cross-database atomicity.

Therefore no historical reservation code was copied. The next implementation must first add reservation ID plus reservation fencing generation to the current encrypted job schema and migration; then implement a durable jobs-database operation journal with a fixed jobs DB -> reservation ledger lock order, owner-authenticated binding, claim/renew/complete/cancel coupling, revocation cleanup, and bounded startup recovery. Interrupted inference must never be automatically replayed.

### Fresh cloud-consent CI snapshot

Refreshed PR #1610's exact-head workflow runs for `e2dd9be8dca34f2da0435a26713b28c65e39f43e`. The worker service, specialist handler, built-in authentication, capability contract, workflow safety, approved activation/workspace, specialist coordinator, dependency audit, execution evidence, authentication abuse, provider worker, engineering workflow, and durable workflow store checks are passing. Authorized task retries, quality gates, inference encryption, read-only tools, unified task runtime, learning regressions, specialist audit, and supervised recovery were still queued or running at the time of this snapshot. This is not yet a complete green matrix.

PR #1611's inspected run `50492783078` remains a stale validation of merge ref `95c8599f8549488f849e645e62a72e5c20871587`, whose #1610 base was `77af48dda753355d86f23ae5e031ed495b815a37`. Its quality-gate failure must not be treated as a current-head result after #1610's test corrections. A fresh exact merged-head run is still required.

No local tests, cross-platform reruns, or clean-install validation were performed during this review.



## 20 December — device-agent dependency chain and open security issues

Re-inspected the historical device-agent PR chain (#531–#538) and the still-open device issues #563, #564 and #568 against the active #1606 integration branch.

### Dependency and reachability findings

- #531 (authenticated device registry) is still open and targets `main`; its source branch is `feature/device-agent-registry`.
- #532 (device heartbeat API) is still open and is stacked on #531.
- #533 (cross-platform paired-device heartbeat client) is closed as merged into the historical #532 branch, not demonstrated as integrated into the current #1606 tree. Its source branch contains `core/device_agent_client.py` and `tests/test_device_agent_client.py`.
- #534 and #535 are marked merged into their historical feature-branch parents, but those parents are not the current #1606 integration base. #536 and #537 are closed without merge; #538 remains open on a separate remote-worker branch.
- The active #1606 tree has `core/device_pairing.py`, `core/lan_devices.py`, and the encrypted inference-job API, but does not contain `core/device_agent_client.py` or the historical heartbeat registry/API modules. Do not infer that a closed-as-merged stacked PR reached the current application branch.

### Open issue #563 — heartbeat sequence concurrency

The historical #533 client allocates sequence numbers by reading a local file, writing a fixed sibling `.tmp` file, and replacing the state file. There is no inter-process lock. Two clients sharing a token and sequence path can allocate the same sequence; fixed temporary names can race. The issue requires a portable cross-process serialization strategy, unique same-directory temporary files, restrictive permissions, crash-safe state handling, and Linux/macOS/Windows concurrency tests. A missing or corrupt sequence must not silently reset a server-side high-water mark.

### Open issue #564 — credential-safe endpoint handling

The historical #533 client uses a default urllib opener that follows redirects, and its URL validation does not explicitly reject embedded user-info. The issue requires rejecting all redirects for authenticated heartbeat requests, rejecting URL user-info/query/fragment and unsupported URL forms, enforcing HTTPS except explicit loopback development, and proving that bearer credentials never reach a redirected request or error log.

These issues are not fixed by the current #1606 tree because the client itself is absent. The safe implementation point is the client/registry/API dependency chain, not a speculative patch to the unrelated remote inference transport. First reconcile #531/#532 API contracts and current pairing ownership; then port the client with both issue fixes and a cross-platform test matrix. Do not revive #533 as a new PR or assume its old branch is current.

### Open issue #568 — reservation before placement dispatch

The issue correctly states that `DistributedModelScheduler.plan()` is read-only and cannot guarantee capacity after planning. Its required atomic reservation, owner/device quotas, idempotency, fencing, safety margins, and terminal cleanup remain tied to the reservation lifecycle gap documented above and #576. Placement must remain a plan-only advisory until reservation binding and worker-side fence validation are integrated.

### Disposition

No historical device-agent code was cherry-picked in this pass. No issue is marked fixed or closed. The next safe sequence is: reconcile registry/API ownership (#531/#532), implement sequence/endpoint protections (#563/#564) in the client, integrate capacity publication and reservation fences (#568/#576), then port the remote-worker transport only after the active encrypted job contract is preserved. Cross-platform exact-head CI and revocation/concurrency tests are mandatory.


## 20 December — exact-head CI and legacy capability reconciliation

### Current integration CI snapshot (20 December 2026)

The following counts are workflow runs attached to the exact PR head SHAs, not a release certification:

- PR #1606 head `bac1807b215064f0ed8424ad452977b363f500f8`: 15 successful, 3 in progress, 14 queued, no failures reported at the time of inspection. The matrix is incomplete.
- PR #1610 head `e2dd9be8dca34f2da0435a26713b28c65e39f43e`: 21 successful, 1 in progress, 1 queued, no failures reported at the time of inspection. The matrix is incomplete.
- PR #1611 head `64bc2f142bae59b8b5870b1926bf0775e6a196e0`: 23 successful, 1 failed, 1 cancelled. The failed Yuki quality-gates run is an older stacked snapshot and must be refreshed after the consent base is reconciled; it is not a green release gate.

The #1611 failed quality-gates run had two distinct failure groups: (1) Windows unit-test shard a-e failed in `test_legacy_destination_table_migrates_writer_fence_digest` during TemporaryDirectory cleanup with WinError 32 because `legacy-artifacts.sqlite3` was still open; (2) Ubuntu unit-test shard f-j had two `test_hybrid_providers` failures because that branch's assertions expected the older allowlist-only cloud routing behavior. The current #1610 head has request-bound consent expectations, but #1611's base snapshot is older. Do not paper over the Windows failure with ignored cleanup errors or treat the hybrid tests as a reason to weaken consent enforcement. Reproduce the handle lifecycle and reconcile #1611 against the current #1610 base before rerunning exact-head CI.

### Historical reservation PR #1088

PR #1088 remains open on `fix/inference-cancel-releases-reservation-20261121` at `9eec350b48be4ea1797a8f28be7fb1f108b47c52`, based on `feat/inference-job-reservation-binding-20261121`. Its changed paths include `core/device_resource_reservations.py`, `core/device_pairing.py`, `core/inference_jobs.py`, `api/inference.py`, and runtime/API tests. This is a coherent reservation/revocation/cancellation lineage, but its job persistence schema is not interchangeable with the active encrypted inference payload schema. Port only the reservation state machine and invariants after adding versioned reservation/fencing fields to the encrypted schema; preserve job-store lock ordering, owner authentication, idempotent release, crash recovery, and no automatic replay of side-effecting work. Do not merge the stacked branch wholesale.

### Historical learning and memory PRs

- #1595 (41 files) contains consent-gated experience/preference stores, insight/recommendation services, learning reconciliation, maintenance leases, and task-runtime wiring. The active integration already contains selected reconciliation and strategy-advisor regression work. Reconcile unique preference/experience-store contracts and consent enforcement before porting; do not duplicate the existing runtime reconciliation or strategy tests.
- #1599 (62 files) contains semantic retrieval metrics, memory conflict/correction handling, storage health/routing, PostgreSQL owner-operation coordination, and production bootstrap. Selected semantic retrieval, metrics, conflict primitives, and authorization-audit maintenance are already represented in the integration. The PostgreSQL coordinator is not a drop-in replacement for the active shared owner-operation fence: its DDL-in-constructor and authority boundary must be resolved before production composition.
- #1498 (41 files) is the shared application-runtime/Brain lineage. The active integration already includes the canonical runtime composition direction; inspect only unique missing capabilities rather than replaying its divergent runtime and API changes.

### Language and acceleration policy

Keep Python as the canonical orchestration and application layer, TypeScript for the UI, and Rust for narrowly scoped security/performance boundaries when measured. CUDA/C++, Triton, JAX, and Mojo/MAX are optional acceleration paths, not a parallel rewrite. Require representative benchmarks, reproducible build/toolchain support, fallback behavior, and parity tests before adding native dependencies. Ordinary conversations must not silently update foundation-model weights; improvement should use consented memory, retrieval, explicit feedback, evaluations, and reviewed training-data pipelines.

### Immediate integration order

1. Finish the current #1606 and #1610 exact-head CI matrices; diagnose the Windows SQLite handle owner and verify the current #1611 hybrid-provider tests against the request-bound consent contract.
2. Reconcile #1611's base and rerun its full matrix; do not merge while stale failures or queued checks remain.
3. Adapt reservation primitives from #1088 to the encrypted inference schema and test cancel/revoke/claim/renew/complete crash windows.
4. Reconcile #531/#532 device ownership/API contracts, then implement #563/#564 client hardening and #568 capacity reservation before enabling remote dispatch.
5. Port only missing #1595/#1599 capabilities after confirming they are not already present and can use the canonical owner-operation and consent contracts.

No code change, issue closure, PR merge, clean-install verification, or production certification is implied by this audit update.

### 20 December follow-up — inference lease clock determinism

Issue #560's no-automatic-replay state transition was already present in the active encrypted `InferenceJobService`: an expired running claim is failed with `worker_lease_expired_no_replay`, its lease token hash is invalidated, and a stale worker cannot complete it. The remaining testability gap was that lease timestamps used the module wall clock directly.

The active integration now accepts an optional callable clock and uses that same injected clock for job creation, claim expiry, lease renewal, completion and cancellation timestamps. The focused regression advances a controlled UTC clock beyond the lease, verifies the expired job is not reclaimed, and rejects late completion with the old claim token. This is a targeted deterministic-testing improvement, not evidence that the complete inference/reservation lifecycle is production-ready.

Commits pushed to the existing #1606 branch:
- `a386ca94dabd39ee54350e9f0d74c823229a78a6` — inject clock into inference job service.
- `8c3238fbac65c93130a29d29a3da357d3b0682ac` — deterministic lease-expiry regression.
- `9f354cd5770e84f72d7bf52316f338abc49a4f7b` — apply injected clock consistently to all lease/job state timestamps.

Verification status at this update: source and test files were re-fetched from the branch and the new regression is present. No local test execution was performed; the latest commit did not yet expose a new Actions run in the connector response. Keep issue #560 open until exact-head CI and broader worker/reservation race tests pass.


## Reservation ledger port update — 2026-12-20

The first narrow slice of historical PR #574 has now been ported onto the active #1606 branch; this supersedes only the earlier statement that the standalone ledger files were entirely absent:

- `core/device_resource_reservations.py` now provides atomic SQLite capacity accounting, owner-scoped idempotency, hashed reservation tokens, bounded expiry/renew/release, and monotonically increasing fencing generations.
- The port rejects stale and future-dated capacity snapshots, validates integer resource quantities without accepting booleans, and rejects non-ASCII reservation tokens rather than normalizing them.
- The database now uses `prepare_private_sqlite_path`, protecting the database inode and parent directory (including SQLite WAL/SHM sidecars) under the repository's existing private-file policy.
- `tests/test_device_resource_reservations.py` covers resource accounting, concurrent overcommit prevention, stale/future capacity, expiry, renewal/release fencing, idempotency, owner isolation, invalid input, token encoding and POSIX file permissions.
- `.github/workflows/device-resource-reservations.yml` adds a nine-cell Python 3.10–3.12 × Ubuntu/macOS/Windows matrix. At the first exact-head refresh, Ubuntu/Python 3.10 compile and test steps passed; the other eight cells were queued. This is partial evidence, not a full matrix pass.

**Important boundary:** this ledger is not yet bound to `InferenceJobService`, `api/inference.py`, device revocation, or the canonical launcher. It must not authorize dispatch by itself. The remaining #576 work is the compatible port of the historical #1084–#1088 durable reservation-to-job saga, adapted to the current encrypted inference schema, owner-erasure fence, authenticated device identity, exact job lease tokens, and existing database lock order. Required acceptance includes crash/restart windows, orphan reservation recovery, cancellation/completion/revocation, stale worker rejection, cross-owner isolation and cross-platform CI. Keep reservation-aware dispatch disabled until these are implemented and proven.


## Lock-held reservation fencing boundary — 2026-12-20

A second, narrow capability has been ported from historical PR #1086:

- `DeviceResourceReservationService.with_active_reservation(..., operation)` validates the exact owner/device/task/reservation ID/fencing generation, active status and unexpired lease.
- It holds a SQLite `BEGIN IMMEDIATE` transaction on the reservation ledger while the dependent callback executes. A callback exception rolls back the ledger transaction.
- The documented lock order for future callers is the shared pairing/inference-jobs database transaction first, then the reservation ledger. The primitive does not itself acquire or verify the first lock; callers must own that transaction.
- Tests cover the lock being held against a competing writer, owner/device/task/generation mismatch, released/expired leases and callback failure.

The new primitive is not yet called by `InferenceJobService`, `AuthenticatedInferenceAPI`, the device-agent revocation path, or canonical runtime composition. It therefore does not yet fence actual dispatch, renewal, completion or cancellation. The next port must adapt the historical #1087/#1088 schema and saga to the current encrypted payload and lease-token contracts; do not enable reservation-aware dispatch until durable intent/recovery, device revocation and all cross-database crash windows are covered.


## Owner-scoped reservation recovery metadata — 2026-12-20

The reservation service now exposes `get_reservation_by_id(owner_id, reservation_id)` and `get_reservation_by_idempotency_key(owner_id, idempotency_key)`. Both return only non-secret reservation metadata; neither returns the raw reservation token nor its stored hash. Queries are owner-scoped, and tests cover cross-owner invisibility and secret-field absence. These are read primitives for the upcoming durable saga/reconciler, not a replacement for authenticated API authorization or operation journaling.


## Reservation-fenced inference job lifecycle — 2026-12-20

A compatible first-stage port of the historical #1087 reservation binding has been integrated into the current encrypted inference job service:

- Additive migrations persist `reservation_id` and `reservation_fencing_token` on inference jobs.
- `bind_reservation` only binds a queued job after checking the owner/device/task/generation against an active, unexpired ledger reservation while holding the pairing/jobs DB write transaction first and the ledger write lock second.
- When a reservation service is explicitly configured, worker claims ignore unbound jobs and fail closed on stale reservation fences.
- Job lease renewal now renews the exact resource reservation generation and job lease in the same nested-lock critical section.
- Successful/failed completion and owner cancellation release the exact reservation generation while the job transition callback executes under both locks. Callback failure rolls back the ledger release.
- Runtime composition accepts an explicit `device_reservations` dependency and rejects a service instance that differs from the one configured on `InferenceJobService`.
- Tests cover unbound claim rejection, exact generation binding, claim/renew/complete, capacity release on cancellation, expiry rejection, and rollback when the dependent callback fails.

This is not yet the complete #1088 durable saga. The authenticated HTTP reservation endpoint, intent journal, crash/restart reconciliation, orphan cleanup, and device-revocation-to-ledger release still need integration. Existing deployments that do not explicitly configure a reservation service retain the legacy job path; do not treat that as reservation-enforced dispatch. Production rollout must configure the same trusted reservation service in both the inference job service and canonical runtime, and keep dispatch disabled until the durable saga/revocation recovery work is complete.


## 20 December follow-up — exact-head CI refresh and revocation gap

Refreshed the active #1606 branch at `a066d799ebb5d937a8c4982bf8a09aed8c0450f6` and queried its push-triggered Actions runs. Six workflows completed successfully: execution-evidence staging, workflow-engine safety, authentication/login-abuse regressions, dependency-manifest audit, inference-payload encryption security, and durable workflow-store tests. The main `Yuki quality gates` run remained queued across its unit-test, installed-CLI and desktop-smoke matrix; consent-aware learning had one Ubuntu job in progress and its macOS/Windows jobs queued. The nine-cell reservation matrix had three completed successes (macOS/Python 3.10, macOS/Python 3.12, Windows/Python 3.11) and six queued cells. This is partial exact-head evidence, not a green release gate.

### Revocation integration finding

The current `DevicePairingService.revoke_device` transaction revokes the paired device and cancels queued/running inference jobs in the shared pairing/jobs SQLite database. It does not directly release the corresponding rows in the separate resource-reservation ledger. Device authentication therefore fails closed immediately, and reservation capacity is bounded by lease expiry, but an active reservation can remain marked active until its ledger lease is lazily expired. This is a bounded resource-reclamation gap, not permission to dispatch after revocation.

Do not patch this by adding an unjournaled second-database write to `revoke_device`. The safe completion is a durable revocation/reservation operation journal in the shared pairing/jobs database, idempotent ledger release keyed by owner/device/reservation generation, and startup reconciliation for both crash windows (journal committed before ledger release; ledger release committed before journal completion). Recovery must never resurrect or replay cancelled inference work. Add crash/restart tests and owner/device/generation isolation before calling the revocation saga complete.

No source code or runtime behavior was changed by this audit refresh. PR #1606 remains draft; no PR was created or merged, and no local test or clean-install run was performed.


## Historical PR #1088 re-audit — 20 December 2026

A full changed-file/patch review of PR #1088 (`fix/inference-cancel-releases-reservation-20261121`, based on the older #1087 branch) confirms it contains a substantial durable recovery implementation, not merely a cancellation callback. Its design adds an `inference_reservation_operations` journal in the shared pairing/jobs database; journals reservation intent before writing the separate ledger; uses owner-scoped idempotency and non-secret lookup; reconciles stale intents, orphan reservations, binding-before-ack and cancellation/ledger-release-before-job-commit windows; journals completion; clears worker lease credentials; and integrates device revocation through a pending-revocation journal plus startup reconciliation. It also adds device-agent admission fences, API response handling for pending revocation, runtime composition validation and a broad set of crash-window/concurrency tests.

This is the preferred reference implementation for completing the saga. It must still be ported selectively: the current #1606 branch has encrypted inference payload columns and an evolved `InferenceJobService` constructor/claim/renew/complete/cancel flow; the current branch does not contain `core/device_agent.py`; and #1088 is based on an older branch chain. Do not merge or bulk-cherry-pick #1088 merely because GitHub reports it mergeable against its own base. First map every touched method/schema and port the operation-journal invariants onto the current encrypted job store, then restore device-agent code and authenticated API/runtime composition with exact pairing/reservation/auth service identity checks.

Required compatibility gates before enabling dispatch: preserve the current encrypted payload migration and AAD contract; retain owner/device/task/reservation ID/fencing-generation checks; keep lock order shared pairing/jobs DB then reservation ledger; ensure pending revocation blocks heartbeat, capacity publication, claim, renewal and completion; recover revocation, reservation, cancellation and completion operations idempotently at startup and worker polling; never replay inference or resurrect a released/expired reservation; and fail startup closed when required recovery cannot drain. Add tests for both crash windows of every cross-database operation, concurrent revoke/admit/claim, restart recovery, owner isolation, and the exact production runtime graph.

PR #1088 remains open/draft and was not merged or modified. No implementation was ported in this audit update. #1606 remains draft; its release gate is still exact-head CI plus clean-install/security/production acceptance.


### File-level compatibility map for the #1088 port

Compared current #1606 files against the #1088 head:

- `core/inference_jobs.py`: current encrypted implementation is 494 lines; #1088's saga implementation is 842 lines. Current already has exact reservation binding and basic fenced claim/renew/complete/cancel, but has no `inference_reservation_operations` journal, no reserve/complete/reconcile operation methods, no orphan-release compensation, no pending-terminal-operation guards, and no device-revocation transaction helper. Port only these missing state-machine operations while preserving current cipher/AAD, migrations, injected clock and lease-token hashing.
- `core/device_pairing.py`: current 273 lines vs #1088's 423. Missing revocation journal schema and begin/complete/list/pending transaction guards, plus callback-capable idempotent revocation semantics. The existing immediate revoke path cancels jobs but does not fence all admission/worker operations on a durable pending intent.
- `core/device_resource_reservations.py`: current 414 lines vs #1088's 678. Current has core reservation CRUD, fenced renew/release and capacity publication, but is missing `revoke_device_reservations` and bounded stale-expiry reconciliation present in #1088.
- `core/device_agent.py`: absent from #1606; present as a 433-line historical module. This is a whole missing capability, not a one-line patch. It includes device heartbeat/capacity outbox handling and the revocation reconciler; port with its security and test dependencies rather than creating a stub.
- `api/inference.py`: current 248 lines vs #1088's 435. Missing owner-facing reservation endpoint and durable intent/bind/ack orchestration, worker lease-renew endpoint, strict completion payload validation, pending-revocation response handling, and optional device-agent integration.
- `api/runtime.py`: current runtime is a newer 630-line composition root; #1088's runtime is an older 241-line module. Do not replace it. Port only the exact type/identity/database checks and bounded startup recovery calls into the current composition contract, after the new service graph is explicit.

This comparison confirms #1088 has valuable implementation, but its source is not safe to copy as whole files. The work is a coordinated state-machine port across six files plus tests; the order must be pairing journal and reservation ledger primitives, inference operation journal/reconciler, device agent, authenticated API, then runtime startup recovery. Keep remote dispatch disabled until all recovery and exact-head CI gates pass.

### 20 December 2026 — first durable device-revocation journal slice

The current encrypted integration branch now has a first-stage revocation recovery primitive, selectively adapted to its existing pairing and reservation contracts:

- `core/device_pairing.py` creates `device_revocation_operations` and records a pending owner/device revocation in the same `BEGIN IMMEDIATE` transaction that revokes the credential and cancels queued/running inference jobs.
- Device authentication and active-device ownership checks fail closed while a revocation is pending.
- `pending_device_revocations(limit=...)` provides bounded reconciliation reads; `complete_device_revocation(...)` invokes an idempotent external-release callback while holding the pairing DB write lock, then acknowledges the intent. Callback failure leaves the intent pending. If the process crashes after ledger release but before pairing commit, the callback is safely retried.
- `core/device_resource_reservations.py` adds `revoke_device_reservations(owner_id, device_id)`, an idempotent ledger operation that releases all active reservations for that exact owner/device.
- `tests/test_device_pairing_revocation_saga.py` covers pending-intent persistence, credential fencing, callback retry, owner isolation, bounded reads, and ledger release idempotency.

This is deliberately a primitive, not a complete production reconciler. There is not yet a canonical device-agent supervisor that drains all pending intents on startup and during operation, nor are heartbeat/capacity publication and every inference claim/renew/complete path yet wired to the pending-revocation fence. Direct reservation service calls must remain behind an authenticated, revocation-aware composition boundary. Do not enable remote dispatch on the basis of this slice alone.

The cross-database operation is recoverable only if the release callback is idempotent and the host actually runs reconciliation. Full crash/restart tests, concurrent revoke/admit/claim tests, Windows/macOS CI, authenticated API wiring, device-agent restoration and canonical runtime composition remain required. No local tests or exact-head CI pass is claimed.

## 20 December follow-up — bounded device revocation host lifecycle

The current integration branch now contains:
- `core/device_revocation_reconciler.py`: bounded pending-intent drain; invokes the idempotent reservation release callback and leaves failed operations pending.
- `core/device_revocation_scheduler.py`: explicitly started async scheduler; finite work runs off the event loop; exceptions are reduced to a stable non-sensitive error code; close waits for the current cycle.
- `api/runtime.py`: runtime-owned pairing/reservation dependencies and opt-in `configure_device_revocation_supervision()`; ASGI lifespan starts the scheduler and shutdown awaits it before closing application resources.
- `tests/test_device_revocation_reconciler.py`, `tests/test_device_revocation_scheduler.py`, and a runtime lifespan regression in `tests/test_api_runtime.py`.
- `.github/workflows/device-revocation-saga.yml`: 9-cell OS/Python matrix now includes runtime compile and targeted regression execution.

This closes the missing scheduler/lifecycle composition slice only when the embedding host explicitly calls the configure method before ASGI startup. It does not yet fence all device heartbeat/capacity/admission operations, and it does not establish an authenticated remote device API. The exact new head must pass the updated workflow and broader quality/security gates before release. No local tests or exact-head CI pass is claimed.


## 20 December follow-up — revocation-fenced reservation admission

Added directly to the existing integration branch:
- `DevicePairingService.with_active_device()` holds the pairing/jobs SQLite `BEGIN IMMEDIATE` write lock while a dependent admission callback runs, and fails closed for revoked or pending-revocation devices.
- `DeviceResourceReservationService.bind_pairing_service()` binds one canonical pairing authority. When bound, `publish_capacity()` and `reserve()` execute under that lock before opening the reservation ledger. This preserves the documented pairing DB → reservation DB lock order used by job claim/renew/complete and revocation compensation.
- Canonical `build_conversation_runtime()` binds the exact configured `device_pairing` instance to the exact `device_reservations` instance after validating the inference service shares the same reservation service.
- `tests/test_device_reservation_admission_fence.py` covers active-device admission, post-revocation reserve rejection, pending-revocation capacity publication rejection, and pairing-authority rebinding rejection.
- The 9-cell revocation workflow now compiles and executes the new admission tests.

This closes the admission race only for reservation services bound through canonical runtime composition. Standalone unbound ledger instances retain the low-level behavior for existing internal/test uses; they must not be exposed as a production admission API. Device heartbeat/capacity-outbox registration and authenticated remote worker lifecycle remain outstanding. No local tests or exact-head CI pass is claimed.


Concurrency regression added for revocation-fenced admission: the test pauses reservation creation while the pairing write lock is held, starts revocation on a second thread, verifies revocation cannot overtake admission, then runs the durable reconciler and asserts the just-created reservation is released. This exercises the documented pairing DB → reservation ledger ordering without relying on sleeps for the admission boundary.


## 20 December follow-up — current branch reconciliation check

Rechecked the live branch graph after the latest #1606 updates. These comparisons are directional (base → candidate) and are not merge approvals:

- #1610 (integration/classified-cloud-consent-dec19) is 10 commits ahead and 210 behind the current #1606 integration branch; GitHub reports it diverged/non-mergeable. Reconcile it against the latest #1606 head before attempting integration. Do not merge or rebase blindly.
- #1611 (integration/cloud-consent-provider-composition-dec19) is 15 commits ahead and 3 behind #1610; it remains stacked on #1610 and should be reconciled only after #1610 is stable.
- #1088 (fix/inference-cancel-releases-reservation-20261121) is 289 commits ahead and 2,187 behind #1606; it is not a safe cherry-pick or merge source.
- The heartbeat/capability implementation in #1088 includes core/device_agent.py, replay-resistant sequence tracking, bounded hardware metadata, and a durable capacity outbox. The current #1606 branch does not contain that module. The historical implementation expects pairing helpers (with_authenticated_device, with_active_device_ids, and is_device_revocation_pending) and reservation-ledger capacity-sequence methods that are not present in the current services. It must be adapted to the current pairing/revocation transaction model and ledger schema; copying the file alone would leave runtime errors and could weaken revocation fencing.
- #1595 and #1599 remain on the older approval-bound sandbox foundation rather than the current #1606 lineage. Their unique preference-learning and owner-memory capabilities should be extracted selectively after the cloud-consent and current runtime contracts are stable; do not merge their stale branches wholesale.

No branch was rebased, force-pushed, merged, or cherry-picked during this audit. Exact-head CI for #1606 remains required before release.

## 20 December follow-up — device-agent pairing contracts

- Added DevicePairingService.with_authenticated_device(token, callback). Authentication, last-seen update and callback execution occur while the pairing/jobs SQLite BEGIN IMMEDIATE lock is held, so a heartbeat-style state transition cannot pass a concurrent revocation fence.
- Added with_active_device_ids(owner_id, callback) to provide a bounded active-device snapshot while the same write lock prevents a concurrent revocation from changing the set during the callback.
- Added the public is_device_revocation_pending(owner_id, device_id) query backed by the durable revocation journal.
- Added focused tests for callback identity, invalid/revoked credentials, active-device filtering and callback validation. The device-revocation matrix now includes this module in both path filters, compileall and pytest commands.
- These methods are compatibility primitives only. The historical DeviceAgentService is still not ported into this branch: its capacity-sequence APIs and atomic durable outbox integration are absent from the current reservation ledger. Do not enable heartbeat-driven capacity admission until sequence watermark persistence, staged-publication crash recovery, runtime composition and race/restart tests are implemented.

## 20 December follow-up — durable capacity sequence fencing

- Added a per-owner/device `device_capacity_sequences` high-water mark to the reservation ledger. The table is created idempotently with the existing ledger schema and persists across process/service restarts.
- Added `publish_authenticated_capacity(token, sequence, ...)`: it authenticates the paired device while holding the pairing/jobs SQLite write fence, then atomically advances the sequence watermark and updates the capacity snapshot in the ledger. The lock order remains pairing/jobs DB → reservation ledger, matching revocation and reservation admission.
- Replayed or out-of-order sequence numbers raise `StaleCapacitySequence`; invalid metrics and invalid credentials do not advance the watermark. The API intentionally rejects this operation if the ledger is not bound to a pairing authority.
- Added tests for monotonic sequences, duplicate/stale replay rejection, restart persistence, revoked/invalid devices and validation rollback. Added the test module to the cross-platform CI path filters, compile step and pytest command.
- This closes sequence replay fencing for direct authenticated capacity publication. It does not yet provide a durable device-side heartbeat outbox, delivery acknowledgements, registration API, or restart replay of unacknowledged observations. Those remain prerequisites before activating a remote device-agent service.

## 20 December follow-up — device-agent heartbeat and capacity outbox

- Restored `core/device_agent.py` as a current-branch implementation rather than copying the historical file verbatim. It uses the current `DevicePairingService.with_authenticated_device` lock fence and the current reservation ledger's sequence-fenced publication API.
- Heartbeats accept only bounded hardware metadata (OS/architecture strings, CPU/RAM/storage integers and a bounded GPU list), enforce strictly increasing per-device sequence numbers, and expose owner-scoped presence snapshots. No commands, code, arbitrary payloads or remote execution are accepted.
- When the reservation service is enabled, heartbeats require complete capacity metrics. The local heartbeat and capacity outbox commit first; the ledger update then runs under the already-held pairing fence. If the ledger is unavailable, the outbox remains durable and `retry_pending_capacity(token)` can replay it after restart. Replayed/stale capacity sequences are discarded only when the ledger watermark proves a newer/equal sequence was committed.
- Added tests for authenticated publication, heartbeat replay, outbox recovery after simulated ledger failure and service restart, revoked credentials, and strict metric validation. CI now compiles and runs the new service and tests in the existing 3-OS/3-Python matrix.
- This service is a bounded registry and capacity publisher only. It does not dispatch remote work, install agents, or expose an HTTP route. Runtime composition, authenticated heartbeat API, startup outbox reconciliation, and race/crash tests across concurrent revocation remain to be completed before enabling device-agent traffic.

## 20 December follow-up — authenticated device-agent API composition

- `AuthenticatedInferenceAPI` now optionally mounts `POST /v1/devices/heartbeat` (device bearer; exact `{sequence,status,capabilities}` body), `POST /v1/devices/capacity/reconcile` (device bearer; empty body), and `GET /v1/devices/heartbeats` (browser session; owner-scoped presence). Device credentials cannot access owner presence, and owner sessions cannot submit device heartbeats.
- `build_conversation_runtime` accepts an optional `DeviceAgentService` only when it shares the exact configured pairing and reservation service instances. It is passed into the existing authenticated inference API wrapper; no new listener or unauthenticated route is introduced.
- Added API regressions for heartbeat, owner-scoped presence, stale sequence conflict and revoked credentials, plus a concurrent heartbeat/revocation race test. The focused workflow now compiles the API modules and runs both API and service tests.
- The route is opt-in and the remote agent does not dispatch jobs. Production enablement still requires full CI, host startup recovery of pending outbox rows, revocation/outbox crash tests, and clean-install validation.


## 20 December follow-up — legacy PR inventory and safe extraction order

### Historical reservation/device-agent PR #1088
- PR #1088 remains open/draft on the older inference-reservation lineage. Current integration contains an adapted heartbeat service, durable capacity outbox, sequence watermark, authenticated API routes, and pairing/revocation fences; it is not a wholesale integration of #1088.
- Remaining gap: automatic host-startup reconciliation of pending capacity outbox entries is not composed into the runtime lifecycle. The explicit authenticated retry endpoint is available, but it is not equivalent to host-owned recovery. Keep remote dispatch disabled until startup recovery, crash/restart and revocation-race tests, and exact-head CI are complete.

### Learning and preference PR #1595
- PR #1595 remains open/draft and non-mergeable against an older approval-bound sandbox base. The current integration branch already contains the principal learning experience/preference stores, insight engine, learning service, reconciliation supervisor and maintenance lease modules. Matching filenames are not proof of semantic equivalence; review consent revocation, owner isolation, bounded retention, lease fencing and idempotent reconciliation before porting anything.
- Preserve the distinction between conversational memory/preferences and explicit offline-training consent. Ordinary conversation is not permission to train model weights.

### Owner-memory/storage PR #1599
- PR #1599 remains open/draft and non-mergeable against the older approval-bound sandbox base. Current integration contains selected semantic-memory, memory-conflict, retrieval-metrics, owner-memory and authorization-audit maintenance capabilities.
- These changed paths were not present on the current integration branch during this audit: `core/storage_health.py`, `core/storage_routing.py`, and `core/postgres_owner_operation_coordinator.py`. Treat them as candidates for dependency/security review, not blind file copies. The PostgreSQL coordinator must not introduce implicit startup DDL and must share the canonical conversation owner-work fence. Storage routing/health need explicit lifecycle ownership, bounded retries and fail-closed behavior.

### Classified cloud-consent PRs #1610 and #1611
- PR #1610 remains open/draft and non-mergeable, based on the current integration branch. It introduces `core/cloud_consent_store.py` and classified provider-routing policy changes; the consent store is absent from current integration.
- PR #1611 remains open/draft and mergeable relative to #1610, not relative to current integration. It adds provider/local-brain application composition and factory integration. Evaluate it only after #1610 is reconciled.
- Acceptance gates: local-only default, explicit per-request consent, trusted authorization bound to principal/policy/provider/prompt digest, replay prevention, immutable provider destination, revocation, durable audit and restart/failure tests. No cloud route should be enabled through compatibility fallback.

### Live CI snapshot and integration policy
- At integration head `f7915f8febeb70c7b68293f440505b1e2625245a`, the PR-triggered workflow query returned 34 runs: 7 completed successfully, 1 in progress, 22 queued and 4 pending; no completed failure was reported in that snapshot. This is not a full required-check pass.
- PR #1606 remains draft and unmerged. No new PR, branch rebase, force-push or merge was performed during this audit.
- Extraction order: (1) finish device outbox host recovery and exact-head tests; (2) reconcile #1610 cloud consent and then #1611 provider composition; (3) extract missing storage health/routing and PostgreSQL coordination from #1599 after owner-fence and migration contracts are settled; (4) finish semantic review of #1595 consent-aware learning and lease/reconciliation integration.
- Keep Python as canonical orchestration and policy. Add Rust/CUDA/C++/Triton/JAX/Mojo/MAX only where profiling demonstrates a concrete bottleneck or isolation boundary.


## 20 December follow-up — reservation cancellation semantics

- Added host-owned device capacity-outbox recovery and ASGI lifecycle integration in the current branch (see the earlier scheduler follow-up in the integration PR). This closes the previously documented startup-recovery gap at the runtime API level; production launcher opt-in and exact-head CI remain required.
- Reconciled one concrete lifecycle edge case from historical reservation work: cancelling a queued/running job whose exact bound reservation generation has already expired must still cancel the job. The cancellation transition now treats a stale active-generation fence as proof that the exact generation cannot be released; it cancels only the job row while leaving the stale ledger record untouched. It never attempts to release a newer or unrelated generation.
- Added a regression proving the job becomes cancelled after reservation expiry, while the ledger record is not falsely reported as released and the old generation still fails its active fence.
- Commits: `2c855218fbce36586cc1c2354a7fa60e4c0260f3` and `adb0cc8882c7d26bdb8bd5e8c600e44c70d70915`.
- The existing `.github/workflows/tests.yml` discovers `tests/test_inference_jobs.py` in its bounded unit-test shards; no additional workflow or PR was created.
- Exact-head workflow results for this latest commit were not yet returned by the GitHub query. No local test run or clean-install verification is claimed.

### Canonical device-agent launcher reachability — 20 December 2026

A source-level review of the current canonical local web composition found that
the device-agent recovery work is not yet reachable through `api/launcher.py`:

- The non-strict launcher constructs `DevicePairingService` and encrypted
  `InferenceJobService`, but does not construct or pass a
  `DeviceResourceReservationService` or `DeviceAgentService`.
- `build_conversation_runtime` accepts both services and validates that they
  share the exact pairing and reservation instances. `ConversationRuntime`
  exposes explicit pre-startup configuration for device-revocation supervision
  and capacity-outbox recovery, and its ASGI lifespan owns scheduler startup
  and shutdown.
- The canonical launcher currently calls neither configuration method. Thus
  the reservation/heartbeat/capacity-outbox recovery path added to the runtime
  is not composed by the ordinary local web entry point. The existence of the
  API endpoints and schedulers is not evidence that this path is active.
- Strict production mode intentionally rejects the hosted device execution
  feature set until it is composed under the central authorization gateway.
  Do not weaken that restriction as part of the local launcher fix.

Required implementation sequence:

1. Extend the trusted inference-job factory to accept an explicit reservation
   service; keep database paths, key custody and service identity explicit.
2. In the non-strict local launcher, construct the private reservation ledger
   and device-agent store under the configured private workspace, bind the
   ledger to the exact pairing service, and pass the same instances to the
   inference-job service and `build_conversation_runtime`.
3. Configure device-revocation and capacity-outbox schedulers before ASGI
   startup, with bounded defaults and the existing runtime-owned lifespan.
4. Add launcher composition tests proving exact-instance identity, opt-in
   lifecycle behavior, startup rollback and scheduler shutdown. Preserve strict
   production-mode rejection tests and ensure no import-time/background startup.
5. Run the focused device-agent, reservation, launcher and runtime suites on
   the exact integration head before claiming this capability is usable.

No code was changed by this audit entry. This is a confirmed integration gap,
not a claim that the existing service implementations are defective.

### Local launcher device-agent composition — 20 December 2026

The previously recorded launcher gap has now been addressed on the integration branch:

- The non-strict local launcher creates the private reservation ledger and device-agent SQLite stores beneath the already-private Yuki workspace.
- The reservation service is bound to the exact `DevicePairingService`. `DeviceAgentService` receives that same pairing and reservation instance.
- `build_inference_job_service` now accepts the typed optional reservation service and passes it into `InferenceJobService`; the canonical launcher supplies the exact same ledger instance.
- `build_conversation_runtime` receives `device_reservations` and `device_agent`, where its existing identity checks reject mismatched dependencies.
- Before returning the local runtime, the launcher opts into the runtime-owned device-revocation reconciler and capacity-outbox recovery scheduler. ASGI lifespan remains responsible for starting and draining them; imports and construction do not start background work.
- Strict production mode continues not to construct or expose these hosted device execution services until the central authorization composition is completed.

Regression coverage was added to `tests/test_api_launcher.py` for shared service identity and both scheduler configuration calls. The existing device-revocation cross-platform workflow now includes launcher/factory compilation and launcher tests on its Ubuntu/macOS/Windows × Python 3.10–3.12 matrix.

This is a source-level implementation and test addition only. No local test execution, exact-head CI pass, clean-install result, or production deployment has been established yet. Remote inference dispatch remains gated on the separate durable reservation-operation saga and authenticated dispatch API.

### Device-agent workflow coverage correction — 20 December 2026

A follow-up review of `.github/workflows/device-revocation-saga.yml` found two concrete CI wiring defects after launcher composition:

- The `push.paths` filter omitted `api/launcher.py`, `core/inference_runtime.py`, and `tests/test_api_launcher.py`, so a direct push affecting only those paths would not trigger this focused workflow.
- The compile step referenced `api/inference_runtime.py`, but the factory module lives at `core/inference_runtime.py`. That would make the focused compile command target a nonexistent path.

Both defects are corrected in commit `e6d17b79aef2e9b236a65dd5382e53912d14b570`: push path filters now include all three launcher/factory paths, and the compile target uses `core/inference_runtime.py`. Source-level verification confirms the wrong path is absent. No workflow run is currently reported for this exact commit, so the correction is not yet CI-verified.

### Reservation/job cross-database crash boundary — still a release blocker

The reservation ledger and inference jobs share no SQLite transaction. Existing callbacks preserve the normal lock order and roll back both states when a callback raises, but a process crash after the reservation database commits and before the jobs database commits can still leave a terminal reservation with a non-terminal job (or the inverse for other transitions). Reserve-then-bind can also leave an active reservation if the process exits between the two operations. Exact-generation fencing prevents stale generations from authorizing work, but it does not itself provide durable saga recovery.

Do not enable remote inference dispatch or mark the reservation lifecycle production-complete until a durable prepare/commit journal and idempotent restart reconciler cover reserve/bind, cancel, complete/release, expiry, and revocation. Recovery must verify owner, device, job, reservation ID, and fencing generation; it must never release a newer generation. This gap remains intentionally open rather than papered over with a best-effort cross-database transaction.

### Exact-generation reservation binding retry — 20 December 2026

The inference-job reservation bind operation previously rejected every retry once a job already held a reservation ID. A caller that successfully committed the bind but lost its response could not safely distinguish that success from a conflicting bind. The integration now treats a retry as idempotent only when the job remains queued and the supplied reservation ID and fencing generation exactly match the persisted binding; it revalidates the exact reservation under the ledger write fence before returning the existing job. A different ID or generation is rejected as `job_reservation_binding_conflict`, and a released/expired reservation cannot be accepted as a successful retry.

Regression tests cover same-generation retry and mismatched-generation rejection. The focused device-revocation workflow now includes `core/inference_jobs.py` and `tests/test_inference_jobs.py` in both pull-request and push path filters, compilation, and pytest selection. This narrows one important retry ambiguity but does not solve the separate process-crash window between commits to the reservation ledger and job database; the durable cross-database saga remains a production blocker.

### Inference-job regression workflow inclusion — 20 December 2026

A final workflow review found that `tests/test_inference_jobs.py` had been added to the path filters and compile command but was not yet included in the focused workflow's pytest invocation. Commit `a69c35bd449fed2624c853c57b11da0dc7578d59` adds that test module to the executed pytest command. The latest exact-head workflow set has started; at the time of this audit, the focused revocation matrix was queued and the reservation regression matrix had one Windows job in progress. No result for the newly included inference-job tests is available yet.

Historical issue #574 documents the original reservation primitive's integration boundary. Current work now connects reservation admission, exact-generation job binding, lease/terminal transitions, device revocation and launcher lifecycle, but does not yet close the durable cross-database crash-recovery gap. Historical PR #1088 remains a source for selected lifecycle ideas, not a safe bulk-merge candidate. Its branch and schema history must be reconciled semantically against the current encrypted inference-job and reservation contracts.

### Durable cancellation-release outbox — 20 December 2026

The first terminal-transition crash-recovery slice is now implemented for **job cancellation**. The jobs database commits the cancelled state and a reservation-release outbox record in the same SQLite transaction. The outbox stores owner, device, job/task, reservation ID and fencing generation; it contains no reservation bearer token. Reconciliation verifies all of those fields before releasing, treats an already released or expired exact generation as resolved, and blocks identity mismatches rather than touching another generation. Transient ledger failures leave the operation pending.

The runtime builder performs a bounded startup reconciliation (up to 1,000 pending operations), so a process restart can recover a cancellation whose release response was lost or whose process stopped after the jobs-DB commit. The focused regression test simulates a lost response after the ledger commit, reconstructs the job service, and verifies that the durable outbox converges to completed.

**Scope remains partial:** completion/release, reservation renewal, reserve-then-bind, expiry and device-revocation transitions still need equivalent durable operation intents and recovery semantics. Startup reconciliation is bounded; operations beyond the limit remain pending for a later startup. The distributed inference dispatcher remains gated. Exact-head CI must pass before this change is considered validated; no local test execution is claimed.

## 2026-12-20 follow-up: recoverable inference completion

The inference completion path now uses the existing durable reservation-operation outbox instead of attempting to commit the job terminal transition inside the reservation-ledger callback.

- The job database commits the terminal status, encrypted result payload (when configured), cleared worker lease, and exact reservation-release intent in one transaction.
- The outbox operation ID is `complete:<job_id>`; its record binds owner, device, job, reservation ID, and fencing generation.
- The bounded reconciler releases only that exact generation. If the ledger release commits but the caller loses the response, the pending outbox remains and a later pass observes the already-released exact generation and marks the operation completed.
- A new regression test simulates response loss after ledger commit, constructs a fresh job service, reconciles the pending operation, and verifies both the terminal result and outbox completion survive.

This closes the specific completion-release response-loss/crash window by making the job-side terminal result and release intent durable before touching the separate ledger. It does **not** implement reserve-before-job creation recovery, nor does it prove production startup supervision for every lifecycle operation. Remote dispatch remains gated until those gaps, authenticated lifecycle composition, and exact-head CI are verified.

Validation status: changes were pushed to the existing integration branch. The GitHub push-run query returned no runs for the new commit at the time of this update; no local test execution or passing CI result is claimed.

### Durable reserve-before-bind inference saga — 20 December 2026

- Added `inference_reservation_intents` in the jobs database. `create_reserved_job()` commits the queued job and its stable owner-scoped idempotency intent together before calling the separate reservation ledger.
- Reservation creation is recovered by the stable idempotency key. If the ledger commits but its response/read is lost, a later reconciler discovers non-secret reservation metadata and binds the exact reservation ID and fencing generation. The bearer token is neither persisted nor reconstructed.
- Reconciliation is bounded, validates owner/device/job/resource amounts and active expiry, preserves the pairing/jobs DB → reservation ledger lock order, and never binds an expired/released generation. Terminal jobs are handled without allocating fresh capacity; if a reservation was already created, only that exact generation is released.
- `claim_next()` performs recovery only after authenticating the worker and limits work to that device. Runtime composition performs a bounded startup reconciliation before serving traffic.
- Reusing an idempotency key with changed request data is rejected. Capacity/ledger outages leave the intent pending for retry; ambiguous or mismatched states are blocked rather than dispatched.
- Added regression coverage for a committed reservation with a lost response/read, restart recovery, cancellation before allocation, and idempotency-key payload conflicts.

This closes the previously documented reserve-before-bind orphan window at the service layer. It does not by itself provide a public authenticated reservation-creation API, a production remote-dispatch path, or evidence that the new code passes CI. Remote dispatch remains disabled until exact-head CI, lifecycle/revocation concurrency tests, API authorization composition, and operational acceptance pass.

### Authenticated reservation-backed inference creation — 20 December 2026

- The authenticated owner endpoint `POST /v1/inference/jobs` now selects the reservation-backed creation path whenever the canonical `InferenceJobService` has a reservation ledger configured. In that mode it requires explicit memory/CPU/GPU requests and an owner-scoped idempotency key; the owner ID is always taken from the authenticated session.
- The API delegates to `create_reserved_job()`, which durably writes the queued job and reservation intent before touching the ledger. It returns only the public job representation; the worker cannot claim the job until the exact reservation generation has been bound.
- The legacy non-reservation local mode retains its existing request shape. The reservation-backed mode rejects missing or extra fields, and reports idempotency conflicts as HTTP 409.
- Added API regression coverage for required resource fields, capacity-backed creation, owner identity, stable retry behavior and changed-payload rejection.

Remote dispatch remains gated. This endpoint is not a replacement for cloud consent, model/provider authorization, user quota policy, or a complete production operations review. Exact-head CI and the reservation/revocation concurrency matrix must pass before enabling hosted execution.

### Secret-bound idempotent reservation retry — 20 December 2026

- `DeviceResourceReservationService.reserve()` now accepts an optional caller-generated `reservation_secret`. Callers opting in must generate a high-entropy URL-safe value (e.g. `secrets.token_urlsafe(32)`) and retain it securely for retry.
- The ledger persists only SHA-256 of the secret. A retry returns the original active reservation only when owner, idempotency key, device, task, resource vector and secret hash all match. Comparisons use constant-time `hmac.compare_digest`.
- A missing or different recovery secret cannot recover the token. Changed request data remains an idempotency conflict. Expired/released reservations cannot be revived through retry. Existing callers that omit the optional secret keep the previous non-recoverable-token behavior.
- The inference job saga continues to use owner-scoped non-secret metadata lookup and exact reservation ID/fencing generation; it does not persist or reconstruct the bearer token.
- Added regression tests for same-secret retry, mismatched/missing secrets, token-hash-only persistence, and malformed recovery secrets.

Callers must treat the recovery secret as a credential: do not log it, put it in URLs, or persist it in plaintext. The API endpoint has not yet been extended to expose raw reservation-token recovery; this is a service-level capability pending an authenticated lifecycle API and exact-head CI.

### Classified cloud-consent capability recovered from historical PRs — 20 December 2026

Selective port from the divergent `integration/classified-cloud-consent-dec19` / PR #1610 and provider-composition work, without merging either historical branch:

- Added `core/cloud_consent_store.py`: SQLite single-use consent grants bind owner, task, public classification, exact prompt digest and provider-destination digest. Only grant/binding hashes are stored; TTL is bounded; consume/revoke are atomic conditional transitions.
- Added an optional PostgreSQL adapter with verified TLS by default, bounded pool configuration, database-clock expiry, explicit schema initialization and health check. It is not enabled by default; production migrations remain the deployment responsibility.
- Added `CloudConsentGrantService`: grant issuance requires a trusted human principal, a host-supplied explicit-approval verifier and durable audit callbacks. If the post-issue audit fails, it revokes the not-yet-returned token.
- Added `CloudConsentAuthorizationPolicy`: requires the base policy to approve first, then consumes the exact single-use public export grant. The shared `AuthorizationGateway` still audits the decision; audit failure denies the operation (and the one-shot grant remains burned).
- Restored deterministic local-first provider routing and `HybridProvider.generate_classified()`. Cloud generation requires a named allowlisted task, public classification, explicit consent, provider capability, trusted principal, policy revision and the shared audited gateway. Compatibility/default generation remains local-only.
- Added dedicated consent-store and classified-routing regression suites plus provider-routing documentation.

Integration boundary: the canonical launcher currently does not construct a trusted UI approval verifier or issue cloud-consent grants. Therefore these primitives are deliberately not wired to live cloud dispatch. Without explicit host composition, the hybrid provider denies cloud generation. Do not enable cloud routing until the authenticated approval UI/API, provider identity/destination binding, policy configuration and end-to-end production acceptance tests are integrated.

### Device heartbeat client security recovered from historical #533 — 20 December 2026

- Added `core/device_agent_client.py` and the `yuki-device-agent` CLI entry point. The client reports bounded hardware metadata and submits heartbeat sequence/status only; it does not accept remote commands or dispatch workloads.
- Endpoint validation rejects URL user-info, query strings, fragments, malformed hosts/ports and non-HTTPS remote endpoints. HTTP is allowed only for loopback development.
- Production requests use an opener with a redirect-denying handler. All redirects, including same-origin redirects, are rejected before any second request can receive the bearer token.
- Sequence allocation uses a cross-process advisory lock (`flock` on POSIX, `msvcrt.locking` on Windows), unique same-directory temporary files, file fsync, atomic replacement and POSIX directory fsync. Lock/state symlinks are rejected where the platform supports `O_NOFOLLOW`; sequence files fail closed when missing after initialization or corrupt.
- Added tests for multi-process monotonic allocation, corrupt/missing state, symlink rejection, private file modes, HTTPS/loopback validation and same-/cross-origin redirect rejection. Added a Windows/macOS/Linux × Python 3.10–3.12 CI matrix and operational documentation.
- The client is not yet composed into the launcher or device enrollment UX. Operators must securely provision the bearer token and sequence-file path; server-side monotonic sequence enforcement remains authoritative.

### Owner-memory PR #1599: deterministic storage routing and health recovery — 20 December 2026

Recovered the standalone, policy-only storage capability set into the current integration branch:

- `core/storage_routing.py`: typed storage domains, local/cloud/device classifications, operation allowlists, single-authority registration, owner-scoped resolution and fail-closed route selection. It never opens connections, runs SQL, infers privacy from prompts or falls back to another backend.
- `core/storage_health.py`: explicit health probes; only literal `True` marks a route healthy; failed/non-boolean probes fail closed; withdrawal serializes with probes. Includes read-only SQLite probes and concrete PostgreSQL conversation-store probes; PostgreSQL owner-coordinator probes remain deferred.
- `core/storage_health_supervisor.py`: opt-in lifecycle supervisor with inert construction, bounded interval, synchronous initial checks, periodic monitoring and route withdrawal on stop.
- `core/storage_composition.py`: explicit facade adapters for task runtime, conversation, knowledge and specialist control. Approval/health defaults remain false; adapters expose facades rather than raw connections.
- Added four focused test modules, two operational documents and a Windows/macOS/Linux × Python 3.10–3.12 PR CI matrix.

Important scope boundary: these are recovered, tested-by-CI-target policy/composition primitives, not a live application-wide storage router. They are not injected into the canonical launcher or request paths. Do not route production traffic through them until trusted runtime composition, real startup health probes, authorization checks and cross-platform CI have passed. The 918-line `PostgresOwnerOperationCoordinator` from #1599 was deliberately not copied: its constructor runs schema migrations, so it requires a separate explicit migration/lifecycle redesign before production composition. Owner-memory erasure/fencing changes from #1599 also require separate dependency review; no blind merge was performed.

### Specialist cloud authorization regression

At the exact preceding integration head, the approved-specialist-activation job failed one stale test that expected an allowlisted research role to call the cloud provider without a trusted authorization gateway. Updated `tests/test_specialist_worker.py` to assert compatibility handlers remain local and classified cloud execution fails closed without the gateway. This is a test correction to the new consent contract, not a relaxation of the cloud policy; the rerun is pending.

### Reservation-backed worker lease renewal API — 20 December 2026

- Added `POST /v1/inference/worker/jobs/{job_id}/renew` for paired device workers. The route accepts only a claim `lease_token`, authenticates the device bearer, and delegates to `InferenceJobService.renew_job_lease`.
- For reserved jobs, the existing service validates the active claim token and renews the job lease and exact active reservation fencing generation under the established jobs database → reservation ledger lock order. Owner browser sessions cannot use worker routes; stale claim tokens are rejected.
- Added API regression assertions for reservation expiry extension, stale token rejection and browser-session rejection. Existing idempotency assertions execute before a worker claims the job.
- No raw reservation token or reservation secret is exposed by this API. This does not complete the reservation saga: reserve-intent recovery, expiry/revocation restart reconciliation, authenticated owner reservation inspection/renewal policy, and dispatch gating still require work. Remote inference dispatch remains disabled.
- Existing device client security from issues #563/#564 is present on this branch: cross-process sequence lock and atomic durable state, URL user-info rejection, HTTPS/loopback validation, and a redirect-denying urllib opener. Cross-platform CI for these paths remains required before issue closure.


### Inference reservation saga supervision — 20 December 2026

- Added `core/inference_reservation_scheduler.py`, an explicitly started, bounded host scheduler for both reserve-before-bind intents and terminal-job reservation-release outbox rows.
- Each cycle calls the existing idempotent `InferenceJobService.reconcile_pending_reservation_intents` and `reconcile_pending_reservation_operations` with a bounded batch. Exceptions are sanitized; durable pending rows remain available for retry.
- Wired scheduler ownership into `ConversationRuntime` ASGI startup/shutdown and non-strict local launcher composition. Construction/import remain inert; startup and shutdown are owned by the host. Startup composition still performs the existing synchronous recovery before worker routes are exposed.
- Added scheduler tests for bounded calls, idempotent start, graceful drain, sanitized errors, invalid bounds and ASGI lifecycle ownership. The existing device-revocation CI matrix now compiles and runs these tests.
- This closes the gap where recovery ran only during startup or opportunistically on create/cancel/complete/claim. It does not make the reservation saga production-complete: distributed multi-process scheduling/leases, crash injection across both SQLite databases, expiry/renewal policy, operational metrics/alerts and remote-dispatch acceptance remain required. No remote dispatch is enabled by this change.


### Windows Python 3.12 CI corrections — 20 December 2026

- The first reservation-recovery scheduler matrix exposed four test-fixture errors: `InferenceJobService` and `DevicePairingService` must share the same SQLite database. Updated both the shared fixture and runtime-lifespan test to use one jobs/pairing database while retaining a separate reservation ledger.
- The same run exposed an existing race in `test_device_revocation_scheduler.py`: the test observed the reconciler's thread-side call counter before the event-loop task had assigned `last_report`. The test now waits for both the call and the report before asserting the report's contents. Scheduler semantics were not weakened.
- Latest fixes are committed to the existing integration branch; the device-revocation matrix has been triggered again. The new run is pending at the time of this audit update. No pass is claimed yet.


### Exact integration refresh — 20 December 2026, 10:12 UTC

Rechecked the canonical launcher/runtime and cloud-consent source on the current
integration branch (head observed: `ac59ab144e0dfa09f9b14d62bf6555c6c18401e6`).

- `core/cloud_consent_store.py` is present. The durable grant store and
  request-bound one-shot authorization policy have been selectively recovered
  from the #1610/#1611 lineage; do not copy those files again.
- `api/launcher.py` does **not** construct or inject a
  `CloudConsentGrantService`, consent store, authenticated human-approval
  verifier, or durable cloud-consent audit writer. `api/runtime.py` likewise
  does not expose an owner-authenticated grant issue/revoke surface.
- The local-first provider policy therefore remains a useful fail-closed
  foundation, not a complete owner-facing cloud-consent feature. Do not enable
  cloud generation merely because the store and policy modules exist.
- Next safe integration unit: define a host-owned approval-verification
  contract; bind grants to the authenticated principal, task, exact prompt
  digest, immutable provider destination/model identity and policy revision;
  compose one shared store/service/audit writer through the canonical runtime;
  expose narrow authenticated issue/revoke operations; then test replay,
  expiry, restart, audit outage, owner isolation and provider-identity changes.
  If a host cannot provide those trust anchors, cloud generation must remain
  disabled.
- The launcher currently composes local owner memory/learning and local device
  services only in non-strict mode. The learning reconciliation worker and
  maintenance lease are present but are not started by the launcher; trusted
  owner enumeration, separate maintenance authorization and shared erasure
  fence identity remain required before enabling it.
- Exact-head Actions snapshot for this refresh: canonical launcher/runtime
  checks passed on Ubuntu and macOS, with Windows still running. Cloud-consent,
  device-reservation/revocation and learning matrices were queued/in progress.
  These partial results do not establish a full CI pass. No local test suite,
  clean-install, multi-process production, or release acceptance is claimed.

This addendum supersedes earlier wording that described the cloud-consent store
itself as absent. It does not change the remaining host-composition gap.


### Agent Skill installation and portable-path security refresh — 20 December 2026

The current integration now has a complete acquisition-to-filesystem *primitive chain* for data-only Agent Skills:

- GitHub HTTPS transport is restricted to the required GitHub API routes, rejects redirects and bounds time/response size.
- Acquisition pins an immutable commit and complete recursive tree; selected resources are previewed and verified against Git blob object IDs.
- core/verified_skill_installer.py revalidates each blob digest and the SKILL.md manifest at the filesystem boundary, then binds approval to owner, repository, immutable commit, selected skill path and a SHA-256 digest of the full resource manifest.
- Installation uses private staging, exclusive file creation, fsync and same-filesystem atomic publication. A persistent cross-process OS advisory lock (POSIX flock, Windows byte-range locking) serializes publication and is released by the OS after process exit.
- core/portable_paths.py now provides cross-platform relative-path validation. Windows drive/alternate-data-stream syntax, reserved device names, trailing dots/spaces, control characters, non-NFC names and oversized path components are rejected both during preview and at installation.
- Installed content is accompanied by YUKI_PROVENANCE.json and remains installed_untrusted with execution_enabled=false.

Regression coverage was added for approval binding/denial, forged blob hashes, unsafe paths, lock contention, provenance and Windows/POSIX path portability. The existing external-skill security workflow now includes these tests.

**Still incomplete:** a durable production owner-approval implementation, user-facing CLI/desktop install/list/inspect/update/remove, atomic version switching/rollback, revocation lifecycle, compatibility diagnostics and reviewed runtime registration. The current installer is not a complete skill-management feature and does not activate or execute imported instructions.

The latest commit-level workflow lookup did not return runs for the refreshed branch tip at this inspection. Therefore no exact-head CI pass is claimed. No local test suite or clean-install test was run. PR #1606 remains draft and unmerged.


### Local CLI Agent Skill install workflow — 20 December 2026

The guarded installer is now reachable through the existing CLI as:

- yuki skills external install --repository OWNER/REPO --commit FULL_SHA --skill-path RELATIVE/DIRECTORY

The command fetches only from the pinned GitHub API source, previews the complete supported resource list, parses the already-verified SKILL.md for display, and asks for an explicit local confirmation. It then issues a short-lived, single-use SQLite approval bound to the local owner identity, repository, commit, selected path and complete resource-tree digest. The installer consumes that exact grant before publishing files. Raw approval tokens are never persisted; the audit stores hashes and binding metadata.

This approval store is deliberately local-CLI-only. The local owner ID is not an authentication credential and must not be reused as a hosted/web/desktop trust anchor. A separate authenticated host-owned approval service is still required for those surfaces.

The command does not register or execute imported instructions, scripts or dependencies. Installed content remains untrusted and execution-disabled. The installed-version list/update/rollback/remove/revoke commands and desktop integration remain outstanding. The existing external catalog lifecycle is a separate metadata quarantine and must not be confused with installed resource trees.


### Specialist worker fleet recovery — 20 December 2026

The active integration already contains the production-oriented single-worker
composition in `automation/specialist_worker_deployment.py` and the
host-injected process manager in `automation/worker_process_manager.py`.
The earlier note that the fleet type was absent from the deployment module was
accurate for the historical PR branch comparison, but should not be read as a
claim that the single-worker foundation is missing from the current branch.

The current integration now adds `SpecialistWorkerFleet` and
`WorkerFleetStartupError` on top of those existing contracts:

- Validate every deployment and its activation registry before starting any
  process, so a known inactive specialist cannot cause a partial fleet start.
- Start workers in declared order and request cooperative rollback in reverse
  order after a startup failure; report started, stopped and unresolved worker
  IDs separately.
- Stop workers in reverse order and return explicit per-worker outcomes.
- Expose a side-effect-free public process-manager preflight method and reject
  duplicate worker IDs or already-managed fleet members.

Regression tests cover ordered startup/shutdown, duplicate IDs, revocation
preflight and cooperative rollback. The change is committed as
`6210dab7e1101d68d725716344afeb9be1e179fd` on the existing #1606 branch.
It has not yet been validated by exact-head CI at the time this note is written.

This is a lifecycle primitive, not a complete operator feature. The legacy
`api/worker_fleet.py`, hash-chained audit store and observability API have not
been ported. In particular, the old API's privileged stop action does not
persist an authenticated operator identity in its audit record, and the old
SQLite audit store performs schema DDL in its constructor. Do not expose the
stop route until actor attribution is derived from the authenticated session,
audit schema changes are handled by an explicit migration, and the audit sink
has a documented single-host or shared-durable deployment contract. The
canonical launcher/ASGI host also does not yet compose or start a fleet.


### Durable skill execution gate — exact integration review, 20 December 2026

The current `core/durable_skill_worker.py` still calls
`self.runtime.invoke(skill_name, argument)` in the worker process. Its
single-attempt task policy, lease heartbeat, bounded payload validation and
metadata-only result persistence are useful coordination controls, but they
do not isolate untrusted skill code or bind execution to an authenticated
actor and immutable execution artifact.

The current `core/approved_skill_runtime.py` enforces persistent review and
fresh one-shot invocation approval for externally registered skills. That
approval facade is also in-process: it is not a process boundary, sandbox
attestation, or durable cross-process actor/approval envelope.

The current `core/sandbox_runtime.py` builds restrictive Docker arguments
and parses Docker diagnostics, but explicitly treats capability declarations
and daemon-reported properties as untrusted diagnostics. Its validator
requires host-side attestation that is not implemented; the module does not
launch or attest a sandbox. PR #1556 contributes digest-bound manifests,
nonce/evidence primitives and Linux observations, but its own contract states
that these do not authenticate approvers, attest a runtime, or authorize
execution. PR #1592 is a separate trusted-built-in approval recovery branch
and is not an isolated execution adapter.

Therefore the safe integration seam is still missing. Do not replace
`runtime.invoke` with a method-name convention or trust a worker-supplied
capability object. A production adapter must verify, at the host boundary,
the authenticated actor, current one-shot approval, exact skill/resource
digest, approved sandbox profile and host-observed runtime evidence; it must
carry actor-attributed audit correlation across the process boundary, enforce
cancellation/deadline and output limits, and preserve single-attempt/no-replay
semantics after uncertain side effects. Negative tests must cover digest or
profile substitution, approval revocation, cross-owner task claims, worker
crash, stale lease, audit outage, cancellation races and container teardown.

Until that complete chain is implemented and independently tested, the
durable skill worker must remain classified as an in-process integration
prototype and must not be represented as production-isolated execution.
Keep issue #345 open. Do not merge PR #1556 or #1592 wholesale to claim this
gate is satisfied.


## Selective recovery — trusted cloud provider composition (21 December 2026)

Historical PR #1611's host-composition change has now been selectively applied to the current integration branch rather than merging its divergent base. The provider runtime accepts an all-or-none trusted authorization gateway, human principal and policy revision; the context is passed only when constructing the hybrid provider, including later provider switches. The local Brain and canonical Yuki application builders propagate the same host-owned dependencies. The provider factory rejects partial dependencies and rejects authorization dependencies for non-hybrid providers. Specialist compatibility handlers remain local-only; an allowlist or legacy boolean is not authorization.

Regression coverage was added for initial provider construction, persisted provider switching, canonical application composition, dependency validation, and specialist local-only behavior.

This is a composition seam, not owner-facing grant issuance. The canonical launcher still does not construct the trusted principal/gateway or expose an approval flow that issues request-bound grants. Cloud inference therefore remains unavailable unless a trusted host explicitly injects the complete authorization context. No new PR or merge was created. Exact-head workflow runs for the resulting commits have not yet been returned by GitHub; no test pass is claimed.


## Exact-head integration review — 21 December 2026

- Verified integration branch head: `83537cded17a4fe2509d8f1edf941b1c326a300f`. The latest commit corrects the desktop installed-skill owner-root digest test in `tests/test_desktop_controller.py`.
- PR #1606 remains open, draft and unmerged. Its current base is `fix/knowledge-runtime-protocol-contracts-dec19`; the integration branch is 2,730 commits ahead of `main` and 26 commits behind it according to GitHub's compare API. This divergence is a reason to preserve the current PR base and avoid rebasing or wholesale merges without a dedicated conflict/security review.
- Exact-head PR workflow snapshot: 40 runs, 22 completed successfully, 5 in progress, 13 queued, and no completed failures in that snapshot. This is not a full CI pass. The combined commit-status endpoint returned no status entries. Queued/in-progress jobs are not passes.
- The authenticated cloud-consent API and durable approval/grant stores are present. `CloudConsentAuthorizationPolicy` consumes a request-bound one-shot grant, and `HybridProvider.generate_classified` enforces an audited authorization request. However, the canonical `ConversationService` → `AgentExecutionLoop` → `AuthorizedProviderAgentAdapter` path does not carry a fresh owner-approved grant reference from the authenticated request into the actual hybrid cloud dispatch. The adapter's approval context is currently supplied at trusted construction time, not minted per task after explicit owner confirmation. Cloud inference must remain disabled/fail-closed until the exact task, authenticated owner, prompt digest, provider destination digest and grant are handed through the execution scope and verified for streaming, retries, provider switches, cancellation, replay and audit failure.
- Production bootstrap documentation and `api.production_bootstrap.build_production_security_context` correctly require host-supplied identity resolvers, policy and independently provisioned audit anchor. The helper is not a turnkey identity provider, policy store, anchor service or deployment secret manager. Do not add a permissive default policy or fabricate trusted identity to make startup appear convenient.
- Historical PRs #1611, #1610, #1599, #1595, #1593, #1608 and #1585 remain open draft and unmerged at this review. Selectively port unique, reviewed capabilities; do not merge divergent stacked branches wholesale. The benchmark catalog remains measurement-plan-only and must not expand autonomy based on scores.
- Current high-priority open issues include #339 (transactional persistence and failure semantics), #368 (safe skill lifecycle and CLI/desktop registry alignment), #345 (durable task idempotency/lease recovery), plus device pairing and inference reservation lifecycle. Keep each open until its acceptance tests and runtime composition are complete.
- No new PR or merge was created as part of this review. No local test suite, clean install, complete exact-head CI, or production acceptance is claimed.
