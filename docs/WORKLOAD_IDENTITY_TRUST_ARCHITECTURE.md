# Workload Identity Trust Architecture



## Implementation status — 2026-12-15

The integration branch has restored the #1183–#1185 Ed25519 credential contract, strict verifier, and host-injected issuer. It also includes a private single-host SQLite replay/revocation state store and TaskRuntime's opt-in credential verification boundary. Task mutations are bound to the current lease generation, subject, audience, task, and action scope when a verifier is configured. AgentTaskJournal supports a host-provided fresh one-use credential for each progress or renewal operation.

The #1181 RFC 7662 introspection alternative was not combined with this implementation because it defines a conflicting trust contract in the same module. The selected Ed25519 design is task/lease-generation-bound and uses a dedicated host signer interface.

Remaining requirements before production enablement:
- production signer backed by a KMS/HSM or equivalent non-exporting host trust boundary;
- authenticated workload bootstrap implementation and key distribution/rotation/revocation operations;
- shared transactional replay/revocation state for multi-host deployment;
- atomic revocation fencing with task mutations (historical #1189 dependency);
- complete central authorization gateway, delegation, policy revision and durable audit composition (#1187–#1207);
- mandatory verifier configuration in production API/CLI/worker composition and end-to-end tests across every worker call path;
- deployment isolation, quotas, resource limits, operational alerts, key rotation runbooks and security review.

The SQLite state backend is intentionally single-host only. The verifier/issuer modules are primitives; they do not by themselves authenticate the host or make remote execution safe. No production workload issuance should be enabled until all requirements above are met.

## Central authorization implementation status — 2026-12-15

A fail-closed `AuthorizationGateway` now evaluates typed requests and requires an audit callback. The gateway is composed into guarded tool dispatch and optionally into TaskRuntime. TaskRuntime resolves an actor to a host-provided Principal and rejects any mismatch between the actor identifier and principal ID. The gateway records decisions before the guarded handler or task mutation proceeds, and audit failure denies the operation.

The audit writer is an injected dependency; current tests use in-memory callbacks. This does not yet satisfy production durable-audit requirements. Central authorization is not yet mandatory across all API, CLI, worker, MCP, coordinator and approval entrypoints. Exact policy-revision pinning and independently anchored audit remain required. Existing compatibility authorization callbacks remain available for local migration and must not be used as proof of production readiness.
