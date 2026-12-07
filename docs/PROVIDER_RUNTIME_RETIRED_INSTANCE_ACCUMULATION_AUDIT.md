# Provider selection retired-instance accumulation audit

Date: 2026-11-29
Repository: trivenico/Yuki
Reviewed revision: efc6b39b52608121099512d2da85fdaddbb7a98f

## Finding

**P3 — Repeated provider selection retains every replaced provider until runtime shutdown.**

`ProviderRuntimeManager.select()` constructs a new provider instance for every accepted selection, persists the selected identifier, and appends the previously active provider to `_retired_providers`. This happens even when the requested provider name is already selected and the factory creates a distinct instance.

The manager does not reclaim retired providers when their request leases drain. `lease_provider()` decrements `_active_leases` in its `finally` block, but performs no retired-provider cleanup. Retired providers are closed only by `close()`, which means their sockets, connection pools, background threads, file descriptors, and other provider-owned resources may remain live for the rest of the process lifetime.

An administrator can therefore cause monotonically increasing retained provider instances by repeatedly selecting a provider. The impact depends on provider implementation and whether the runtime manager is wired into a long-lived service; the source establishes the retention behavior, not a measured resource-exhaustion outcome.

## Evidence

- `providers/runtime_manager.py::ProviderRuntimeManager.select` calls `provider_factory` for each selection and appends the previous active instance to `_retired_providers`.
- `ProviderRuntimeManager.lease_provider` only updates the per-instance lease count when a lease exits.
- `ProviderRuntimeManager.close` is the only code path that iterates retired instances and calls their `close()` methods.
- The existing manager tests verify that active and replaced providers are closed during manager shutdown, but do not cover reclamation after the final lease on a retired instance or repeated same-provider selection.

## Recommended remediation

1. Avoid constructing/replacing the provider when the requested provider is already active and its configuration is unchanged.
2. When replacing a provider, close it immediately if it has no active leases; otherwise mark it retired and close it exactly once when its final lease exits.
3. Keep provider close operations outside the manager lock where feasible, while atomically claiming cleanup ownership under the lock.
4. Add deterministic tests for repeated same-provider selection and for a retired provider being closed only after its final concurrent lease exits.

## Scope and limitations

This is a source-confirmed resource-lifecycle weakness in `ProviderRuntimeManager`. No resource exhaustion or production deployment was demonstrated. The issue is relevant if this manager is used by a long-running application and administrators can invoke provider selection repeatedly. No tests or CI were run for this audit.
