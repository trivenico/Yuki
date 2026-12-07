# Legacy WorkflowRunStore Mutators Bypass Event and Lease Invariants

- **Severity:** Low (P3), conditional on direct store access outside the trusted runtime facade
- **Status:** Confirmed by source inspection; first-party production reachability not established
- **Scope:** `automation/workflow_store.py`, `automation/task_runtime.py`, `tests/test_workflow_store.py`

## Finding

`WorkflowRunStore` retains two legacy lifecycle mutation APIs that do not preserve the invariants implemented by the newer evented APIs:

1. `transition()` changes workflow state and version without appending a corresponding task event. It also permits transitions from `running` to `succeeded` or `failed` without requiring or validating the active worker identity or lease expiry. Its `lease_owner` argument is only used when entering `running`; it is discarded for every other destination state.
2. `mark_expired_running_as_interrupted()` changes expired running rows to `interrupted` and clears the lease, but does not append the `task.interrupted` event. The newer `recover_expired_with_events()` performs the state change and event append atomically.

By contrast, `transition_with_event()` requires the current lease owner and an unexpired lease for successful/failed worker transitions, and commits the state change with its terminal event in one transaction. `recover_expired_with_events()` likewise journals recovery atomically.

## Impact

Any caller that receives the raw store and invokes the legacy methods can:

- mark a running task successful or failed without proving lease ownership or an active lease;
- change lifecycle state without producing the event stream entry expected by task-event consumers and audit views; or
- recover expired tasks without recording the corresponding interruption event.

This can create disagreement between the authoritative row state and the append-only task event stream, and weakens worker ownership if a caller treats the raw store as a safe task-control API.

## Reachability and severity qualification

The inspected task runtime uses the newer evented methods for its public lifecycle operations. Repository tests exercise the legacy methods directly. Repository code search did not establish a first-party production call site for either legacy mutator; external integrations or downstream callers may still use them. This report therefore does **not** claim an observed production exploit or that the runtime facade itself bypasses lease checks.

## Recommended remediation

1. Deprecate and remove the legacy mutators if compatibility permits, or make them private migration/test helpers.
2. If they must remain public, route them through the same transactional event and lease checks as the evented APIs; require an explicit worker identity for worker terminal transitions.
3. Ensure recovery always appends its interruption event in the same transaction as the state change.
4. Add regression tests proving that no public lifecycle mutation can change state without its corresponding event, and that a non-owner or expired worker cannot complete/fail a running task through any store method.
5. Keep raw store references inside the trusted composition/runtime layer; expose only the authorized `TaskRuntime` facade to application-facing code.

## Evidence and limitations

Source review at PR #1346 head `13beb5c1f13593e277b69bc4184b53ad001403bf`. The method implementations and the evented alternatives were compared directly. Existing tests call the legacy APIs; no first-party production call site was established in the inspected repository. Tests and CI were not run for this audit pass.
