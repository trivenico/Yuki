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


## Implementation audit snapshot

The initial branch audit below was superseded by the SQLite schema and adapter
work documented at the end of this file. The remaining production integration
gaps are:

### SQLite runtime integration

- The base SQLite schema now includes ownership metadata and fences legacy
  `WorkflowRunStore` operations to `legacy_unassigned` rows.
- `TenantWorkflowRunStore` implements owner-scoped persistence and lifecycle
  primitives, including approval, cancellation, claim, lease renewal,
  completion/failure, progress/artifact receipts and expired-lease recovery.
- `automation/tenant_task_runtime.py` now provides a per-task
  `TaskRuntime`-compatible facade backed by the tenant adapter. It binds one
  trusted owner context, task ID and worker ID; authorizes task reads, progress,
  lease renewal, completion and failure; and allows `TaskInvocationGuard` to
  re-read tenant-owned lease state before each local or remote tool invocation.
- `automation/tenant_specialist_worker.py` now provides an explicit tenant-bound
  worker path. It claims through `TenantWorkflowRunStore`, binds each task to
  `TenantTaskRuntime`, and completes/fails through owner-scoped lifecycle
  operations. It has no fallback to the legacy global queue.
- `automation/tenant_specialist_worker_supervisor.py` now runs one isolated
  host thread per explicitly constructed tenant worker (bounded to 64 workers).
  Each worker retains its own trusted owner context; duplicate worker IDs are
  rejected; failures and backoff are isolated per worker; shutdown stops new
  claims and joins in-flight synchronous handlers before reporting closure.
  A blocked handler intentionally leaves shutdown pending rather than allowing
  the service to claim it stopped while lease renewals or task mutations may
  still be active. Partial thread-start failure requests shutdown and joins
  workers already started before propagating the startup error. This supervisor
  does not provision worker sessions, provide cross-principal scheduling, or
  perform expired-lease recovery. Recovery
  remains a separately authorized host operation.
- `automation/tenant_specialist_worker_service.py` provides an opt-in
  operator-configured process entry point and the
  `yuki-tenant-specialist-workers` console command. Its
  `YUKI_TENANT_SPECIALIST_WORKER_FACTORY=module:callable` factory must be
  trusted host code that resolves owner contexts and configures service
  authorization. No task/model payload can select that import.
- The tenant supervisor/service are tested integration primitives, not yet
  connected to the production monitor/replanner or deployed host factory.
  The existing `SpecialistTaskWorker` remains a legacy global-queue worker and
  must not receive tenant-owned work. No claim of end-to-end tenant isolation
  is made until every production entry point uses the trusted owner/workload
  context and adapter.
- The separate `yuki_agent_runtime.TaskStore` remains an independent legacy
  queue and must not be connected to the multi-tenant delegation path.

### PostgreSQL runtime integration

- Existing PostgreSQL migrations provide ownership schema groundwork, but there
  is still no verified PostgreSQL runtime adapter with equivalent transactional
  ownership predicates, tenant-scoped idempotency, claims, lease lifecycle,
  event receipts and recovery.
- Migration 0017 remains blocked until every production insert path writes
  trusted ownership metadata and the runtime adapter has matching semantics.

### Required integration gate

Before claiming multi-tenant readiness, wire every API, task runtime, worker,
monitor and tool invocation path to the trusted owner/workload resolver and
tenant-scoped storage; implement PostgreSQL parity; verify existing-database
migrations; and pass the complete supported OS/Python test matrix on the exact
final commit. Keep real Toolbox/MCP execution disabled until live worker lease
fencing is verified on this path.

## Trusted resolver primitive added on integration branch

The branch now includes `automation/task_ownership.py` with an immutable `TaskOwnerContext(tenant_id, owner_principal_id)` and `resolve_task_owner_context(request_context, resolver=...)`. It accepts identity only from an injected trusted host callback, requires the exact context type, validates canonical bounded identifiers, and fails closed on missing context or resolver errors. Unit coverage is in `tests/test_task_ownership.py`.

This is intentionally only the identity-boundary primitive. It does not change `WorkflowRunStore`, add ownership columns, scope SQL, implement tenant idempotency, or make worker claims tenant-safe. The runtime remains non-tenant-isolated until the complete storage migration and every lifecycle call path satisfy this contract. Do not enable multi-tenant worker or Toolbox execution based on this primitive alone.


## Tenant-scoped SQLite lifecycle slice (not yet production-integrated)

The integration branch now includes the following owner-scoped operations in
`automation/tenant_workflow_store.py`:

- Transactional owned creation, idempotent replay, get/list and event reads.
- Approval and cancellation with state changes and audit receipts committed
  atomically. Approval/cancellation require the actor to match the authenticated
  owner principal; privileged administrative actions need a separate explicit
  authorization design.
- Worker claims scoped to the exact tenant and owner principal. Approval-required
  definitions are not claimable until the exact definition has a session-bound
  approval receipt.
- Lease renewal and completion/failure require the exact current worker identity,
  owner scope, expected version and unexpired lease.
- Progress/artifact event writes require the current worker lease and bind the
  event actor to that worker identity.
- Expired-lease recovery is scoped to the exact tenant/principal and atomically
  records an interruption receipt. It never replays work. The operation also
  requires a trusted host authorizer and checks the service actor's
  `task:lease:recover` permission against each exact task immediately before
  mutation; a caller-supplied actor string alone is not authority.
- Legacy global `WorkflowRunStore` claim/read/mutation paths are fenced to
  `legacy_unassigned` rows, so they cannot claim or mutate tenant-owned rows.

Regression tests cover cross-tenant/principal claim isolation, approval gating,
lease renewal, worker identity fencing, completion receipts, expired-lease
recovery and the legacy worker boundary.

**This remains a storage adapter, not a production tenant-safe runtime.**
`automation/tenant_task_runtime.py` now supplies a per-task
`TaskRuntime`-compatible read view backed by the adapter. It binds one trusted
owner context and task ID, enforces the host's `task:read` policy, and lets the
existing `TaskInvocationGuard` re-read tenant-owned lease state before a tool
invocation. Dedicated tests cover the guard against a tenant-owned claim,
authorization denial, task-ID isolation and cancellation.

The new `TenantSpecialistTaskWorker` has integration tests for tenant queue
isolation, approval gating, completion receipts, redacted handler failures,
cancellation during execution, and lease renewal during a handler that runs
longer than its initial lease. It renews through the task-bound runtime using
the host's `task:lease:renew` authorization; heartbeat failure prevents
completion/failure mutation and leaves the task for explicit lease-expiry
recovery.
The runtime facade also has tests for progress, lease renewal and completion.
It is now supported by the dedicated tenant supervisor and opt-in process
entry point, but no trusted deployment factory is supplied by the repository
and it is not integrated with the plan monitor/replanner. Its current queue is
intentionally limited to the same tenant/principal context as the task owner;
cross-principal tenant worker pools require a separate trusted workload
identity and explicit scheduling policy, not a broadened query. PostgreSQL
still needs a matching runtime adapter and lifecycle implementation. Do not
connect real Toolbox/MCP execution or enable multi-tenant production traffic
until these integration and parity gates pass. `TaskToolboxSession` now accepts
an optional host-supplied live invocation guard and composes it with both the
task harness scope and trusted tool policy. The guard is rechecked before each
local side effect; when MCP sessions are attached, they must carry the identical
guard instance so the local and remote task-tool paths share the same live lease
fence. This is an integration primitive with regression coverage, not approval
to enable real tools before the worker execution adapter and deployment gates
are complete.


## Explicit tenant task-agent execution adapter (opt-in)

The integration branch now includes `automation/task_agent_handler.py`. A
trusted host can register a `TaskAgentHandler` for a specialist ID and build
the worker through `build_tenant_task_agent_worker()`. The tenant worker
recognizes this explicit `run_task(...)` contract while preserving the existing
text-only callable handler path.

For each claimed task, the adapter:
- re-reads the authoritative task through the task-bound `TenantTaskRuntime`;
- validates the exact task ID, running state, worker lease owner and attempt;
- creates a live `TaskInvocationGuard` tied to that claim;
- requires the trusted Toolbox factory to return a `TaskToolboxSession` sharing
  both the exact task harness and exact guard instance;
- adapts the configured provider through `ProviderAgentAdapter` and executes
  only through the bounded `AgentExecutionLoop`;
- checks cancellation/lease state between model turns and again before
  accepting the final result.

The task definition can supply the goal text, but it cannot select the harness,
tool registry, trusted tool policy, provider, tenant, or permissions. Those are
all supplied by the trusted worker factory. The adapter fails closed if a
configured token budget cannot yet be enforced by the provider loop. Existing
text-only handlers remain the default; real-tool execution is not enabled by
the service configuration until deployment-specific host factories, durable
audit, sandboxing, and CI gates are verified.
