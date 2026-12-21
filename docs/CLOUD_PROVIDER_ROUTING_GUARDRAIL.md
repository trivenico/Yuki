# Cloud provider routing guardrail

**Status:** cloud inference is deliberately disabled in the canonical local provider factory/runtime until trusted execution-scope consent is integrated.

## Current behavior

- The hybrid provider defaults to local inference.
- A task name in `YUKI_CLOUD_TASKS` is routing configuration, not authorization.
- `HybridProvider.cloud_routing_enabled` is false.
- Calling `generate_for` for an allow-listed cloud task fails closed before checking or invoking the cloud provider.
- The integrated terminal reports that cloud routing is unavailable and does not ask the user to approve a request that cannot be safely bound.

## Requirements before re-enabling cloud inference

The provider dispatch boundary must receive a host-authenticated principal and a unique execution ID. A trusted approval service must issue a single-use grant bound to that principal, execution ID, exact prompt digest, classification, provider destination digest, policy revision and expiry. Dispatch must atomically consume the grant and enforce the same binding for streaming, retries, provider switching, cancellation and audit failure. Caller-controlled booleans, task labels, environment allow-lists and generic terminal confirmations are not approval evidence.

Tests must demonstrate rejection of missing, expired, replayed, cross-owner, cross-task, prompt-mismatched and destination-mismatched grants, and verify that no provider request is made on rejection.

## Scope

This guardrail does not remove cloud provider adapters or the future consent architecture. It prevents the legacy task-name-only routing path from sending data before the trusted approval composition is complete. Local inference remains available.

AGI/ASI remain research aspirations; this security boundary is a production prerequisite, not an intelligence capability claim.
