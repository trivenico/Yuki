# Trusted Task Ownership and Tenant Isolation Contract

Status: implementation prerequisite; not an authorization mechanism by itself.

## Security objective

A task belongs to exactly one authenticated tenant and one authenticated principal for its entire lifetime. That ownership is established by trusted host authentication context at enqueue time, persisted atomically with the workflow row, and never inferred from a workflow name, task definition, model output, caller-supplied actor string, worker ID, or idempotency key.

The SQLite and PostgreSQL implementations must enforce the same contract. Until both are deployed and verified, multi-tenant task creation and real-tool worker execution remain disabled.

## Trusted boundary

The HTTP/API or application host resolves the authenticated session into an immutable ownership value:

- `tenant_id`: canonical, non-empty tenant identifier from the authenticated tenant/session record.
- `owner_principal_id`: canonical, non-empty principal identifier from the authenticated identity record.

The resolver is host-owned and receives verified authentication/session state. It must not simply copy a user-provided `actor_id`. The task API requires this ownership value for create and retry. Authorization must separately establish that the authenticated principal may create work for the resolved tenant.

Python object construction is not a security boundary. The trust guarantee comes from keeping the resolver and storage adapter inside the trusted host composition and never accepting ownership fields from model-generated task payloads.

## Persistence invariants

Every newly created workflow row must have:

- `ownership_status = 'owned'`
- non-empty `tenant_id`
- non-empty `owner_principal_id`

Historical rows are migrated to `ownership_status = 'legacy_unassigned'` and remain so. They must not be auto-assigned, listed to an ordinary tenant, claimed by tenant workers, or retried as owned work. A privileged migration/reconciliation process may classify them only from independently verified provenance.

Ownership is immutable after insert. Updates attempting to change tenant, principal, or ownership status must fail at the database boundary. Both backends must reject inserts that omit ownership. No permissive default may silently create a new legacy-unassigned task.

## Idempotency

Idempotency is scoped by tenant, not globally:

- uniqueness key: `(tenant_id, idempotency_key)`
- the canonical request digest includes workflow name and canonical definition
- replay within the same tenant and same key/digest returns that tenant's existing run
- replay within the same tenant and same key but a different digest raises a conflict
- the same key in two different tenants creates two different runs
- owner authorization is checked on every replay; knowing an idempotency key is not authority to read an existing task

The SQLite migration must preserve historical globally unique keys without making legacy rows visible to new tenants. A separate idempotency mapping table keyed by tenant and key is a viable additive migration; any implementation must reserve a non-tenant legacy namespace and enforce uniqueness transactionally. Do not concatenate untrusted tenant strings into a caller-controlled key.

## Read and mutation boundaries

Every task-scoped operation must authorize against persisted ownership, not just a caller-supplied task ID:

- get, events, detail and artifact reads
- approve, cancel, progress, artifact, complete and fail
- retry and lease renewal
- dashboard listing and summaries

A tenant list query must include `tenant_id = authenticated_tenant` in SQL before ordering/limiting. Filtering results after a global limit is incorrect and can both leak existence and starve the tenant's own results.

A cross-tenant task ID must be indistinguishable from a nonexistent task at the public API boundary, unless the product explicitly defines a privileged administrative disclosure policy.

## Worker claim and lease boundaries

The default worker claim operation must require an explicit tenant/workload scope and select only owned queued rows in that scope. A cross-tenant scheduler, if required, is a separate privileged service API with explicit authorization, auditable scope, and bounded fair scheduling; it must not be the implicit behavior of `claim_next()`.

The live task lease fence remains mandatory immediately before every local or remote tool invocation. It is independent from ownership: ownership determines who may access the task, while the lease fence determines which current worker generation may act now.

## Retry

Retry is a new run, never in-place replay. It copies the original persisted tenant and owner exactly; the retry caller cannot supply replacement ownership. Its idempotency namespace is tenant-scoped and derived from the original run plus observed version. It starts with fresh approval state and is claimable only by workers in the same tenant/workload scope.

## Required migration and regression gates

Before enabling this contract:

1. Add additive SQLite migration and PostgreSQL migration with explicit legacy classification.
2. Update every trusted enqueue path to pass resolved ownership; update every direct store insert and test fixture.
3. Add tenant-scoped idempotency with concurrent create/replay tests.
4. Scope get/list/events/mutations and worker claim in SQL.
5. Preserve ownership through retry and recovery.
6. Test existing SQLite databases and existing PostgreSQL rows before/after migration.
7. Test cross-tenant same-key creation, lookup, list, events, approval, cancellation, retry, and claim.
8. Test that legacy rows are invisible and unclaimable to tenant-scoped paths.
9. Run the complete supported Python and OS matrix on the exact commit.

Migration rollout is blocked until all production insert paths supply ownership. In particular, the PostgreSQL insert guard in migration 0017 is intentionally fail-closed and will reject current runtime inserts until the adapter is updated. Do not deploy that migration independently.


## Additional durable queue: agent runtime TaskStore

The repository also contains a separate SQLite queue in `yuki_agent_runtime.py` (`TaskStore` / `agent_tasks`). It is not the same database abstraction as `WorkflowRunStore` and must not be assumed to inherit its migration or authorization changes.

Before this queue is exposed to multiple tenants or connected to the same delegation/tool execution surface, it must independently enforce the same ownership contract:

- Persist immutable tenant and principal ownership on every new `agent_tasks` row.
- Scope idempotency to tenant and include a canonical request digest; the current nullable globally unique `idempotency_key` is not sufficient.
- Scope task detail, approval, cancellation, event reads, results, and all mutations to persisted ownership.
- Restrict `claim_next`, expired-lease recovery, and any scheduler scans to an explicit trusted tenant/workload scope.
- Preserve ownership across retries and recovery; keep pre-migration rows explicitly unassigned and unclaimable by tenant workers.
- Add independent migration, concurrent idempotency, cross-tenant access, legacy-row, and worker-claim tests.

Do not silently treat the two SQLite queues as one shared trust boundary. Inventory their actual deployment and call sites separately. If `TaskStore` is intentionally single-tenant, that must be an explicit deployment invariant enforced by its host configuration and database isolation—not an assumption based on its current schema.

### Current repository classification for TaskStore

The current branch inspection found `TaskStore` defined in the top-level `yuki_agent_runtime.py` module and imported by `tests/test_yuki_agent_runtime.py`. The current `pyproject.toml` package configuration does not include `yuki_agent_runtime` in `py-modules` or its discovered package list, and the installed console-script list does not expose it. This is evidence that it is a legacy/test-only queue in the current packaging configuration, not proof that no external deployment imports it directly.

Accordingly:

- Do not silently treat `TaskStore` as the production delegation queue or merge it into `WorkflowRunStore` without a migration/use-case decision.
- Before release, verify deployed artifacts and downstream integrations for direct imports of `yuki_agent_runtime.TaskStore`.
- If no supported deployment uses it, formally deprecate/remove it in a separately reviewed cleanup after checking compatibility and release notes; its legacy tests alone are not a reason to enable it for new production use.
- If a supported deployment does use it, treat it as a separate single-tenant legacy component until its own ownership migration and authorization facade are implemented. Do not expose it to the multi-tenant delegation/toolbox path.

## Non-goals

This contract does not implement signed workload credentials, tenant authentication, global scheduling, worker provisioning, or tool permissions. It establishes the persistence and authorization invariants those systems must consume. It does not relax task approval, sandboxing, tool policy, audit, or lease fencing.


## Implementation audit snapshot (integration branch)

The current code does not yet satisfy the contract above. This section records the verified gap so that the PostgreSQL DDL is not mistaken for a complete tenant boundary.

### SQLite runtime

- `automation/workflow_store.py` creates `workflow_runs` without tenant, owner, or ownership-status columns. Its `idempotency_key` remains globally unique.
- `WorkflowRunStore.create` performs global idempotency lookup; `get`, `list_runs`, event reads/writes, approvals, transitions, claims, lease renewal, and expiry recovery query by run/task ID or global state without a tenant predicate.
- `automation/task_runtime.py` accepts actor IDs and calls an authorization callback, but it does not resolve or pass a trusted ownership context to storage. Its retry path reads and creates globally scoped records.
- Consequently, no tenant-scoped SQLite API can safely be enabled by adding facade-only authorization. A versioned SQLite schema migration and a complete storage/facade call-site conversion are required.

### PostgreSQL migration state

- Migration `0007_workflow_runs.sql` creates a globally unique `idempotency_key`.
- Migration `0010_workflow_task_ownership.sql` adds tenant/principal/status metadata, classifies historical rows as `legacy_unassigned`, adds immutable ownership enforcement, and adds a tenant/run uniqueness constraint. It does not change idempotency to a tenant keyspace or implement tenant-scoped read, list, event, mutation, claim, or recovery APIs.
- Migration `0017_require_owned_workflow_task_inserts.sql` removes the legacy status default and rejects new rows unless explicit ownership fields are supplied. The current SQLite `WorkflowRunStore.create` path does not supply those fields; do not apply this migration to a deployment that still writes through an incompatible adapter.
- The current `WorkflowRunStore` implementation inspected on this branch is SQLite-backed. The PostgreSQL migrations therefore must not be treated as proof that the application runtime has a PostgreSQL ownership-aware adapter.

### Required integration gate

Before claiming multi-tenant readiness, implement and test the SQLite migration plus all storage methods, and separately provide a PostgreSQL adapter whose SQL enforces the same predicates and idempotency semantics. Exercise both against existing databases, including legacy rows. Keep 0017 deployment blocked until every production insert path is ownership-aware. A schema-only test or a facade authorization test is insufficient.


## Trusted resolver primitive added on integration branch

The branch now includes `automation/task_ownership.py` with an immutable `TaskOwnerContext(tenant_id, owner_principal_id)` and `resolve_task_owner_context(request_context, resolver=...)`. It accepts identity only from an injected trusted host callback, requires the exact context type, validates canonical bounded identifiers, and fails closed on missing context or resolver errors. Unit coverage is in `tests/test_task_ownership.py`.

This is intentionally only the identity-boundary primitive. It does not change `WorkflowRunStore`, add ownership columns, scope SQL, implement tenant idempotency, or make worker claims tenant-safe. The runtime remains non-tenant-isolated until the complete storage migration and every lifecycle call path satisfy this contract. Do not enable multi-tenant worker or Toolbox execution based on this primitive alone.


## Tenant-scoped SQLite storage slice (not yet worker-capable)

The integration branch now includes `automation/tenant_workflow_store.py`:

- An additive SQLite migration adds `ownership_status`, `tenant_id`, and `owner_principal_id` to `workflow_runs`. Existing records remain `legacy_unassigned`; no owner is inferred.
- A database trigger prevents changes to persisted ownership fields.
- A separate `tenant_workflow_idempotency` table provides a composite `(tenant_id, idempotency_key)` namespace and binds the digest to one run.
- The adapter implements transactional owned creation, idempotent replay, owner-scoped get/list, and owner-scoped event reads. SQL predicates include both tenant and principal before limiting results or returning event payloads.
- The legacy globally unique idempotency column is populated with a deterministic opaque tenant/key digest so two tenants can use the same external key without changing the legacy table constraint. A collision with an existing legacy key fails closed.
- Tests are in `tests/test_tenant_workflow_store.py`, covering legacy isolation, same-key cross-tenant creation, replay, payload mismatch, principal isolation, SQL-scoped reads/lists, immutability, and migration idempotence.

**This is not a complete tenant-safe task runtime.** The adapter intentionally has no approve/cancel/progress/artifact/complete/fail/retry/event/lease/claim/recovery methods. The existing `TaskRuntime` and `SpecialistTaskWorker` still use the legacy global store paths. Do not wire this adapter into production workers or enable real-tool execution until every lifecycle operation and worker claim is implemented with persisted ownership predicates and exact-head CI passes. PostgreSQL remains a separate required implementation; this SQLite slice does not satisfy the PostgreSQL contract.
