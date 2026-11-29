# Workflow Store Concurrent Schema Upgrade Race Audit

## Finding

**Severity: Low (P3) — conditional startup availability failure**

`WorkflowRunStore.__init__` performs a read-then-`ALTER TABLE` migration without first acquiring a SQLite write transaction. The constructor's `maintenance_fence` is optional, and `_connect()` does not begin a transaction until SQLite implicitly starts one for a write. Consequently, two processes constructing stores against the same pre-approval schema can both read `PRAGMA table_info(workflow_runs)` before either has added the missing approval columns. The first process adds and commits a column; the second then attempts the same `ALTER TABLE ... ADD COLUMN` based on its stale column set and can fail with SQLite's duplicate-column error. That aborts initialization for the second process.

The race applies only when upgrading an existing database missing one or more of the approval columns and when concurrent constructors are not serialized by the same cross-process maintenance fence. Fresh databases already create the full current schema. The optional fence mitigates this only when every constructor for that database receives the same correctly rooted fence.

## Evidence

- `automation/workflow_store.py`: `WorkflowRunStore.__init__` enters `_connect()`, executes `CREATE TABLE IF NOT EXISTS`, reads `PRAGMA table_info(workflow_runs)`, then loops over missing approval columns and issues `ALTER TABLE ... ADD COLUMN`.
- `WorkflowRunStore.__init__` accepts `maintenance_fence=None`; `_connect()` uses `_null_lease()` when no fence is supplied.
- The constructor does not issue `BEGIN IMMEDIATE` before reading the schema and applying migrations. Other state-mutating store methods explicitly use `BEGIN IMMEDIATE`, demonstrating the available serialization pattern.
- `tests/test_workflow_store.py` checks that an injected fence wraps setup, but does not exercise simultaneous migration from an older schema. The ordinary test fixture constructs the store without a fence.

## Impact and boundaries

A concurrent startup during a legacy-schema upgrade can fail one process's store initialization. This is an availability/startup reliability issue, not evidence of data corruption or an authorization bypass. The issue is not present for fresh databases or when a shared cross-process fence serializes all constructors. No first-party production deployment path was established here that omits the fence; severity is therefore conditional and low.

## Recommended remediation

1. Start an explicit `BEGIN IMMEDIATE` transaction before schema inspection and migration DDL, then re-read `PRAGMA table_info` after acquiring the write lock.
2. Keep the complete schema migration (including index/table creation) in that transaction so another initializer observes the committed schema only after the migration finishes.
3. Consider requiring a maintenance fence in production composition roots, while retaining a documented standalone/test mode if needed.
4. Add a multi-process regression test that seeds a legacy `workflow_runs` table, starts multiple constructors concurrently without a shared fence, and asserts all constructors succeed and each column exists exactly once.

## Validation

Static source and test review only. No runtime reproduction, tests, or CI were run for this pass.
