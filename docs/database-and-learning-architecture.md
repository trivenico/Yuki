# Yuki storage and learning architecture

Status: architecture decision record, 2027-01-02

This document records the intended storage boundaries for Yuki. It distinguishes
capabilities visible on the current `main` branch from integrations that still
require implementation and acceptance. It is not a production-readiness claim.

## Decision

Yuki is local-first by default. Use SQLite for suitable single-user local
persistence and PostgreSQL for shared, concurrent, multi-worker production
state. Add specialized stores only when a concrete workload requires them.
Every store must have an explicit owner, data classification, retention rule,
backup/restore procedure, migration path, and deletion contract.

Do not replicate the same authoritative record across databases without a
documented consistency protocol. Do not introduce infrastructure solely to
increase the technology count.

## Current repository evidence

The current `main` branch includes:

- SQLite-backed local and durable persistence components.
- `core/sqlite_file_security.py`, which applies owner-only POSIX file
  protections and deliberately fails closed for sensitive SQLite paths on
  Windows until protected DACL validation and a lifetime-pinned connection
  factory exist.
- Optional `production-storage` dependencies in `pyproject.toml`, including
  Psycopg and its connection pool.
- `core/postgres_migrations.py`, an explicit migration runner with a
  versioned/checksummed manifest and refusal to implicitly adopt a non-empty
  schema.
- The `main.py db-migrate` dispatch path and `yuki-db-migrate` console script.

These foundations do not establish that every store has a PostgreSQL adapter,
that all Windows persistence is available, or that backup/restore and
multi-region operations have passed acceptance.

## Store selection

| Data/workload | Preferred store | Boundary |
|---|---|---|
| Local preferences and small offline state | SQLite | Per-user, private local state; secure connection lifecycle required |
| Local task and workflow state | SQLite initially | Use durable transactions, owner scoping, idempotency and lease fencing |
| Shared task/workflow state across workers | PostgreSQL | Authoritative shared state; transactional claims and fencing |
| Security audit, leases, cursors and outbox | PostgreSQL for shared deployments; SQLite only for supported local mode | Append-only or explicitly stateful contracts; bounded retention |
| Semantic memory and embeddings | Vector index behind a repository interface | Derived index, rebuildable from authorized source records; owner and provenance filters |
| Documents, media and large artifacts | Filesystem/object storage | Content hashes, encryption, access control and lifecycle metadata |
| Credentials and encryption keys | OS credential store / KMS | Never store plaintext secrets in application tables |

A vector index is not the source of truth for a user's memories. Store the
canonical memory record, provenance, consent and deletion state separately.
The index must be rebuildable and must enforce the same owner boundary.

## Required repository contracts

Storage adapters should be selected through explicit composition, not by
letting domain modules open arbitrary databases. Define and test contracts for:

1. Transaction and isolation semantics.
2. Owner/tenant scoping at every read and mutation.
3. Idempotency and concurrency behavior.
4. Lease expiry, fencing and crash recovery.
5. Schema migration and rollback/forward-recovery policy.
6. Backup, restore and integrity verification.
7. Data export, retention and complete owner erasure.
8. Observability without logging secrets or private payloads.

Avoid pretending SQLite and PostgreSQL have identical locking or transaction
semantics. Contract tests must capture supported differences and concurrency
guarantees.

## Migration and runtime policy

- Database migrations are explicit operator actions; application startup must
  not silently mutate production schemas.
- Validate migration checksums and contiguous history before applying changes.
- Never automatically baseline an unknown, non-empty database.
- Keep connection pools bounded and close them during orderly shutdown.
- Do not perform provider/network calls while holding database transactions.
- Keep local-first operation viable without a GPU or cloud account.
- Treat Windows secure SQLite as unavailable for sensitive stores until the
  protected-DACL and pinned-handle implementation passes real Windows tests.
- PostgreSQL is an opt-in production capability, not a mandatory dependency for
  a minimal local installation.

## Learning and memory policy

Everyday conversations do not update model weights by themselves. Yuki can
adapt through consent-controlled, auditable application state:

- User-approved preferences and corrections.
- Structured task outcomes and reusable strategies.
- Provenance-linked memories and retrieval.
- Explicitly reviewed knowledge updates.
- Evaluation results and human-approved capability changes.

Learning records must be owner-scoped and carry purpose, consent generation,
source provenance, creation time and retention/deletion state. Model training
or fine-tuning is a separate opt-in pipeline with data minimization,
evaluation, rollback and explicit approval. A self-improvement proposal must
not deploy itself.

## Hardware and implementation guidance

The baseline target is CPU-first operation on modest memory. Keep the base
installation small. Python remains the orchestration layer. Add Rust or C++
only for measured native bottlenecks; add CUDA, Triton, JAX or other accelerator
stacks only as optional extras when compatible hardware is present. Keep
TypeScript at the UI/API boundary. Do not make the application require CUDA or
a GPU to start.

## Acceptance gates

Before describing the storage architecture as production-ready, require:

- Windows and Linux security tests on supported environments.
- SQLite race, symlink/reparse-point, sidecar and connection-lifecycle tests.
- PostgreSQL migration, role, pool exhaustion and concurrent worker tests.
- Backup/restore drills with integrity checks.
- Cross-store owner erasure and index rebuild tests.
- Crash/restart recovery and idempotency tests.
- Exact-main CI and packaging acceptance for supported platforms.

Until those gates pass, report each store and platform as supported, blocked or
not yet integrated rather than using a blanket production-ready label.
