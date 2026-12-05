# SQLite Startup Recovery Omits Foreign-Key Integrity Validation

## Finding

**Severity: Low (P3) — incomplete recovery classification**

`core/sqlite_recovery.py:inspect_sqlite_store` classifies a database as `healthy` when `PRAGMA quick_check` returns only `ok`. SQLite's `quick_check` does not verify foreign-key constraints. As a result, a structurally sound database containing orphaned rows can pass the startup recovery gate and be reported healthy even though relational invariants are violated.

This is relevant to `automation/workflow_store.py`, whose `task_events.task_id` references `workflow_runs.run_id` with `ON DELETE CASCADE`. The store enables `PRAGMA foreign_keys=ON` on its own connections, which prevents new violations through those connections, but does not validate or repair violations already present in the file. SQLite foreign-key enforcement is connection-scoped and does not retroactively validate existing rows.

## Evidence

- `core/sqlite_recovery.py`: `inspect_sqlite_store` opens the existing database read-only and runs only `PRAGMA quick_check`; a result containing only `ok` yields status `healthy`.
- `automation/workflow_store.py`: `_connect()` enables `PRAGMA foreign_keys=ON`; the `task_events` table declares a foreign key from `task_id` to `workflow_runs(run_id)`.
- `tests/test_sqlite_recovery.py`: recovery tests cover missing, empty, unsafe, structurally corrupt, and healthy databases, but do not seed a foreign-key violation and assert that recovery detects it.

## Impact and boundaries

A database with orphaned task events or other foreign-key violations can pass the read-only startup gate. Downstream reads may then expose incomplete or detached event history, while operators receive a misleading `healthy` classification. This does not by itself demonstrate a write bypass in normal store operations or physical SQLite corruption. It is an integrity-validation gap, not a claim that WAL recovery is broken.

## Recommended remediation

1. Run `PRAGMA foreign_key_check` in the same read-only inspection connection after `quick_check`.
2. Treat any returned row as a blocking integrity status, without exposing row contents or database paths in the owner-facing report.
3. Add a recovery test that creates the workflow schema, disables foreign-key enforcement on the fixture connection, inserts an orphan `task_events` row, and verifies the recovery gate blocks startup.
4. Keep inspection read-only; do not attempt automatic repair or deletion of orphaned records.

## WAL and backup review

The workflow store requests WAL mode during initialization and sets `synchronous=FULL` on each application connection. The reviewed backup documentation explicitly instructs operators to stop Yuki before archiving data and disclaims transactional snapshot guarantees. No separate WAL checkpoint or backup-sidecar defect was established in this pass.

## Validation

Static source and test review only. No runtime reproduction, tests, or CI were run for this pass.
