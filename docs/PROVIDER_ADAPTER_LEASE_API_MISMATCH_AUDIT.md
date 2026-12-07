# Provider adapter lease API mismatch audit

**Severity:** Medium (P2)  
**Status:** Confirmed source-level integration defect  
**Scope:** Provider runtime lifecycle; normal and streaming agent requests

## Summary

`ProviderAgentAdapter` invokes a manager method named `lease_adapter` whenever its optional `provider_manager` is configured. The current `ProviderRuntimeManager` does not implement that method; it exposes only `lease_provider`.

Consequently, both manager-backed request paths fail before provider generation begins with `AttributeError`. This defeats the intended provider-lifecycle lease protection for any integration that attaches the runtime manager to the adapter.

## Evidence

In `providers/agent_adapter.py`:

- `ProviderAgentAdapter.__call__` enters `manager.lease_adapter(self.provider)` before invoking `generate_chat`.
- `ProviderAgentAdapter._leased_stream` enters the same missing method before obtaining streaming events.

In `providers/runtime_manager.py`, the available lease API is `lease_provider()`, which accepts no provider argument and leases the current adapter provider. No `lease_adapter` definition or alias exists in the reviewed source revision.

The existing `tests/test_provider_runtime_manager.py` explicitly attaches a manager to an adapter and exercises both paths:
- `test_agent_adapter_holds_lease_for_entire_chat_call`
- `test_agent_adapter_stream_lease_lives_until_stream_is_closed`

Those tests therefore reach the missing method and cannot pass against the reviewed implementation.

## Impact

When the adapter is configured with a provider manager, ordinary chat and streaming requests fail before contacting the selected provider. This is an availability/integration failure, not a demonstrated authorization bypass or credential disclosure.

The defect is conditional on `provider_manager` being attached. The adapter's default path with no manager uses its provider directly and is not affected by this missing method.

## Recommended remediation

Implement a provider-specific lease API on `ProviderRuntimeManager` (or update the adapter to use a compatible API) that verifies the requested provider is still the active provider and increments/decrements the correct provider lease count under the manager lock. Preserve safe behavior when a selection changes between adapter lookup and lease acquisition.

Keep the two existing adapter lifecycle tests and add a test proving a stale adapter reference cannot lease a provider that is no longer active.

## Verification limits

This finding is based on source inspection of the PR head. Tests and CI were not run as part of this audit pass.
