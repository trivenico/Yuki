# Task result non-finite JSON value audit

## Scope

Source review at PR #1346 head `e603bbe10748f061190c68197a630d2ad162d5f7`. Reviewed `automation/workflow_store.py`, `automation/task_runtime.py`, `automation/specialist_worker.py`, `automation/specialist_result.py`, `ui/task_views.py`, and related task-runtime tests. Tests were not executed.

## Finding: result persistence accepts non-standard JSON numeric values

**Severity: Low (P3)**

### Evidence

- The shared `_bounded_json()` helper serializes values with `json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))` but does not set `allow_nan=False`.
- Python's default encoder therefore emits the non-standard tokens `NaN`, `Infinity`, and `-Infinity` for non-finite floats instead of rejecting them.
- `WorkflowRunStore.transition_with_event()` uses this helper to persist task results (bounded to 16 KiB), and `WorkflowRunStore._row()` later decodes the stored value with Python's permissive `json.loads()`.
- `TaskRuntime.complete()` accepts arbitrary dictionaries/lists as results; no recursive finite-number validation is applied at the task API boundary.

### Impact

A task completion can be committed with values that are not valid JSON under RFC 8259. Python callers may read these values back successfully, masking the issue, while strict JSON consumers and other language runtimes may reject the serialized result or fail to interoperate. Because the helper is shared, the same acceptance behavior also applies to other persisted JSON structures that use it.

This is a data-format integrity/interoperability issue, not evidence of a privilege bypass or secret disclosure. The specialist worker's text-only result envelope is separately bounded and does not itself generate numeric values.

### Recommended remediation

1. Set `allow_nan=False` in the shared `json.dumps()` call so non-finite floats fail validation before persistence.
2. Add regression tests for `NaN`, positive infinity, and negative infinity nested in result objects and arrays.
3. Verify failed serialization leaves the task state, version, result, and terminal event unchanged through the existing transaction boundary.

### Audit limitations

Source review only; no tests, runtime experiments, or CI jobs were executed.
