# Task JSON serialization pre-allocation resource-boundary audit

## Scope

Source review at PR #1346 head `3b2b74d0a9bac64e72b13c14920b7c343ee4bd70`. Reviewed `automation/workflow_store.py`, `automation/task_runtime.py`, and `automation/workflow_engine.py`. Tests were not executed.

## Finding: JSON byte limits are enforced only after full serialization

**Severity: Low (P3)**

### Evidence

- `_bounded_json(value, limit, field)` calls `json.dumps()` to materialize the complete serialized string, then encodes that complete string to UTF-8 and checks its byte length.
- The configured limits (32 KiB for definitions, 16 KiB for results, and 8 KiB for event payloads) therefore bound persisted data, but do not bound the memory or CPU needed to construct the serialized representation.
- Task completion accepts arbitrary dictionary/list results. Artifact metadata and generic event payloads also accept caller-supplied nested dictionaries.
- The serializer catches `TypeError` and `ValueError`, but not `RecursionError`, which can be raised by deeply nested structures during encoding.
- Workflow definitions are less exposed: their step count and string fields are individually bounded by `WorkflowEngine._validate_step()`. The concern principally applies to results and event/artifact payloads.

### Impact

A caller holding the relevant task capability can submit an oversized or excessively nested object. The byte limit eventually rejects ordinary oversized values, but only after serialization has allocated the intermediate string; deeply nested values can also raise an uncaught recursion exception. Under concurrent requests, this can amplify memory/CPU pressure in the task service.

This is an authenticated resource-exhaustion and robustness concern. Source review does not establish unauthenticated reachability or a demonstrated service outage.

### Recommended remediation

1. Validate object depth, collection cardinality, and aggregate string/byte budgets before serialization, with conservative limits.
2. Use a bounded streaming encoder or equivalent accounting approach so serialized output is stopped as soon as the limit is exceeded rather than materialized in full.
3. Convert `RecursionError` into the same controlled validation failure as other serialization errors.
4. Add tests for deep nesting, very large nested strings/collections, and concurrent rejected submissions; verify no task state/event mutation occurs.

### Audit limitations

Source review only; no tests, runtime experiments, or CI jobs were executed.
