# Yuki database selection and data-routing policy

**Status:** Architecture policy for existing persistence implementations. This document does not claim every adapter is production-enabled or deployment-validated.

## Decision

Yuki uses a small polyglot persistence architecture. A task is routed to the store that owns its data contract, not whichever database is fastest or configured first. The model/planner must never choose a database directly. Storage selection is deterministic application policy based on data domain, deployment topology, privacy classification and owning service.

There is no single universal database and no universal fallback. PostgreSQL is the shared transactional coordination store. SQLite is used for bounded, service-owned relational state on one host. Encrypted owner-memory files remain under the encrypted-memory service until that domain has a reviewed relational migration. Private files are for local configuration and non-authoritative caches only. Redis, MongoDB, DuckDB, a vector database or a hosted document database are not assumed installed or active merely because they may be useful later.

## Existing persistence inventory

| Data domain / workload | Current persistence | Authoritative owner | Selection rule and boundary |
|---|---|---|---|
| Owner operation generations, leases, context gates, durable memory consent and owner audit chain | PostgreSQL (PostgresOwnerOperationCoordinator) | Owner-operation coordinator | Use shared PostgreSQL for multi-process/server operation. It owns cross-process fencing, leases and atomic consent/audit transitions. Do not mirror this state into SQLite or local JSON. |
| Workflow/task run lifecycle, idempotency, approvals and bounded results | SQLite (WorkflowRunStore / task runtime) | Task runtime | Keep on host-local private SQLite for single-host deployment. The task runtime owns schema and transitions. Do not copy SQLite database files between devices or use them as a distributed queue. |
| Specialist manifests, activation pins, desired deployment state, health and tool audit | Separate private SQLite service stores | Specialist control plane | Each service owns its schema and API. These stores are host-local today; do not assume cross-host consistency. Move to PostgreSQL only through an explicit, versioned repository migration when multi-host deployment is required. |
| Knowledge Core scopes, sources, immutable document generations and retrieval metadata | Dedicated Knowledge Core SQLite repository | Knowledge Core | Keep separate from conversations and personal memory. Its own schema/version and authorization boundary apply. Indexing is not enabled merely because the repository exists. |
| Owner personal memory and encrypted memory key material | Encrypted owner-memory store / keyring files | Owner-memory service | Do not store plaintext memory in task, conversation, Knowledge Core or generic audit tables. Preserve owner encryption and consent/fencing semantics. Legacy JSON memory is compatibility/local-only, not production-grade encrypted storage. |
| Local device pairing and inference job state | Private SQLite (DevicePairingService, InferenceJobService) | Device/inference service | Device-local or single-host lifecycle state. Do not replicate SQLite files between Windows and OCI. Remote execution uses authenticated APIs and explicit device identity. |
| Conversation records and other API-owned relational state | Runtime-selected repository configured by owning service | Conversation service | Keep canonical conversation history in the configured conversation repository. Do not create parallel copies in specialist task stores or personal-memory stores. Verify the actual runtime adapter before describing the deployment backend. |
| Local configuration, small non-authoritative state and compatibility metadata | Bounded private files / JSON | Owning component | Never use as a cross-process lock, distributed queue, authoritative owner ledger or secret store. Secrets belong in an OS secret store or approved secret manager. |

A class or file existing in a branch is not proof that its store is injected into the active launcher, provisioned in OCI, backed up, monitored or production-ready. Confirm exact runtime composition and deployment configuration before enabling a route.

## Deterministic routing rules

1. **Classify before persistence.** Every operation carries a domain and privacy class: local_only, cloud_only, this_device_only or any_approved. Missing or invalid classification fails closed; it is never inferred from prompt wording by the model.
2. **Resolve through the owning service.** Conversations go to the conversation repository; task lifecycle to TaskRuntime; owner-operation fencing/consent to the PostgreSQL coordinator; Knowledge Core documents to its dedicated repository; personal memory to the encrypted memory service; device inference to the inference service. The LLM cannot override this mapping.
3. **Honor locality first.** local_only never uploads to OCI or a hosted database. this_device_only stays on the named approved device. cloud_only uses an explicitly configured cloud service. any_approved may use only an approved destination with required capability and consent.
4. **Use PostgreSQL for shared coordination, not as a blanket replacement.** PostgreSQL is authoritative for cross-process owner leases, fencing, consent and audit transitions. It is the preferred future backend for shared task/registry state only after repository contracts, migrations, concurrency semantics, backup and restore are implemented and validated.
5. **Use SQLite for host-local bounded state.** Each SQLite database has one owning service, private file permissions, bounded busy timeout, explicit transactions, schema versioning and backup/restore procedures. SQLite files, WAL and SHM files are not copied live to another host or device.
6. **No silent fallback.** If a selected backend is unavailable, fail or queue the task with a typed storage-unavailable state. Do not silently fall back from PostgreSQL to SQLite, encrypted memory to plaintext JSON, cloud to local, or local-only to cloud. A fallback is permitted only when explicitly declared for that domain and proven equivalent for privacy, durability, consistency and authorization.
7. **No dual writes without an outbox/reconciliation contract.** A transaction has one authoritative commit point. Cross-store propagation uses durable domain events/outbox, idempotent consumers and reconciliation, not best-effort writes to two databases.
8. **No database-file replication.** Windows and OCI communicate through authenticated, versioned APIs/events. They do not sync SQLite database files or share one SQLite path over a network filesystem.
9. **No model-directed SQL or connection strings.** The planner emits a typed operation. Trusted application code resolves the repository and performs parameterized queries. Credentials are injected from a secret store, never prompts, manifests or task payloads.
10. **Backups and erasure follow data ownership.** Every authoritative store and replica is in the backup/restore and account-erasure inventory. Restore must reapply deletion tombstones and owner fences before serving traffic. A deletion is not complete while an untracked backup, export, replica or key remains.

## Database selection by task

| Task | Selected service/store | Why |
|---|---|---|
| Start, renew, release or fence an owner operation | PostgreSQL coordinator | Transactional cross-process locking and generation fencing |
| Change memory-context consent | PostgreSQL coordinator + encrypted-memory service | Consent and audit transition are atomic in the coordinator; memory bytes remain encrypted in their owner store |
| Read/correct/delete personal memory | Encrypted owner-memory service | Owner encryption, provenance, consent and lifecycle rules |
| Create/claim/complete/cancel a workflow | Task runtime / private SQLite on the host | Existing bounded lifecycle journal and compare-and-swap transitions |
| Approve or revoke a specialist manifest | Specialist manifest/activation stores | Immutable digest-bound governance, separate from task execution |
| Search authorized workspace documents | Knowledge Core repository | Separate source scope, generation and authorization model |
| Run inference on a paired Windows device | Device/inference API and device-local provider | Explicit device routing; no cloud upload or file-database sharing |
| Aggregate cross-process owner coordination or consent | PostgreSQL | Shared transactional semantics |
| Cache a derived, reproducible, non-sensitive result | Local bounded cache, if explicitly enabled | Cache is disposable and never authoritative |

## Backend expansion gates

- **PostgreSQL:** required for shared multi-worker state; enforce TLS, least-privilege roles, connection/pool limits, statement/lock timeouts, migrations, point-in-time recovery, restore drills, monitoring and credential rotation.
- **SQLite:** retain for single-host stores; validate filesystem ACLs on Linux and Windows, private database/WAL/SHM files, busy-timeout behavior, migration rollback and backup consistency.
- **Encrypted memory files:** validate key custody, key rotation, atomic writes, backup encryption, erasure receipts and restore-time deletion tombstones. Never downgrade to plaintext.
- **Redis:** consider only for ephemeral cache, rate limiting or transient coordination if a measured need exists. It must not become the source of truth for owner consent, audit, task state or erasure.
- **Vector database:** do not add one until retrieval evaluation demonstrates that the current bounded lexical/local-semantic approach is insufficient. Any future index is derived data, consent-scoped, rebuildable and subject to owner deletion.
- **MongoDB / document stores / DuckDB:** no default role is assigned. Add only for a concrete workload with a measured advantage and a reviewed ownership, consistency, backup, privacy and operations contract.

## Runtime and release gates

Before claiming a backend is active, record its exact launcher injection point, environment/config key, schema version, migration owner, health check, connection lifecycle, authorization boundary and backup/restore path. Before switching a domain, provide a versioned migration with checksums/count reconciliation, a reversible cutover plan where safe, and a tested rollback. Do not run two writable authorities during migration.

A local SQLite success does not prove PostgreSQL correctness; PostgreSQL integration tests must run against the supported server version. An opt-in PostgreSQL test suite is not evidence that OCI has been provisioned. Exact-head CI, migration tests, cross-platform SQLite tests, restore drills and deployment verification are separate release gates.

## Non-goals

This policy does not add a new database dependency, start a database server, enable Knowledge Core ingestion, enable specialist execution, migrate existing records, or declare Yuki production-ready. It prevents new code from inventing storage backends or routing around existing service ownership while integrations are completed.
