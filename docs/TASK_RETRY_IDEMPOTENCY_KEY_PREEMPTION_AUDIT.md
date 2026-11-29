# Task Retry Idempotency-Key Preemption Can Block Retries

- **Severity:** Low
- **Area:** Task retry availability / idempotency namespace
- **Status:** Confirmed by source inspection
- **Scope:** `automation/task_retry.py`, `automation/task_runtime.py`

## Finding

`create_retry_from_source()` derives its retry idempotency key deterministically from the source task ID and expected version:

```python
retry_key = f"retry:{source_task_id.strip()}:{expected_version}"
```

The ordinary `TaskRuntime.enqueue()` accepts caller-supplied idempotency keys and stores them in the same namespace. A task creator who knows a failed/interrupted task ID and version can enqueue an unrelated task using the exact derived retry key before the legitimate retry is requested.

When the legitimate retry runs, it finds that key already occupied. It checks the existing row's request digest and then requires a `task.created` event whose payload contains matching `retry_of` and `source_version`. The pre-created ordinary task lacks that provenance, so the retry operation raises `WorkflowConflict` rather than creating the retry.

Because the source task remains at the same terminal version, repeating the retry request derives the same occupied key and fails again. The collision does not cause execution or approval bypass; it blocks creation of the intended retry.

## Impact

An actor with task-creation capability and knowledge of a failed/interrupted task ID and version can preempt its retry key, causing a persistent retry-availability failure for that source attempt. This is a narrow, authorization-dependent denial of service.

## Recommended remediation

1. Use a separate retry-key namespace/table or generate the retry identity from a server-side random token persisted atomically with the source/version mapping.
2. Ensure ordinary enqueue cannot reserve keys used by the retry mechanism.
3. Add a regression test that pre-creates the derived key through ordinary enqueue and verifies the retry mechanism handles the collision without permanently blocking the source task.

## Evidence and limitations

- Retry keys are derived as `retry:<source_task_id>:<expected_version>`.
- Ordinary enqueue accepts caller-provided idempotency keys.
- Existing-key handling requires retry provenance and raises a conflict when that provenance is absent.
- Source task state/version validation occurs before the existing-key lookup, and the source remains unchanged by this collision.

Source-review finding only. No tests, CI, or runtime experiments were executed for this audit pass.
