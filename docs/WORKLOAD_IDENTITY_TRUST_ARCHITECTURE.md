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

## Lease-bound delegation and revocation fencing — 2026-12-15

The integration branch includes a SQLite-backed DelegationAuthority with task, tenant, agent, lease-generation and scope-bound grants; bounded parent chains; expiry; revocation; and lifecycle events. DelegationAuthority and WorkflowRunStore must share one SQLite database file when used for protected task mutations.

TaskRuntime optionally verifies signed workload credentials against a delegation grant. It repeats the delegation chain check inside the same BEGIN IMMEDIATE transaction as progress/artifact writes, lease renewal, completion and failure. This closes the preflight-to-mutation revocation race for a single-host SQLite deployment. The preflight verification event remains durable; the in-transaction event commits or rolls back with the task write.

Strict enforcement is opt-in and must be enabled explicitly in production composition with `require_workload_delegation=True`. The normal local compatibility runtime does not authenticate a worker cryptographically. This SQLite design is single-host and does not provide multi-host coordination or independent audit anchoring.

## Independent audit anchor and readiness gate

ProductionSecurityContext now requires a host-supplied AuthorizationAuditAnchor and verifies the local SQLite hash chain against its externally retained checkpoint during construction. The checkpoint includes a UTC publication timestamp; production defaults to a 300-second freshness budget and rejects timestamps more than 30 seconds in the future. The externally supervised AuthorizationAuditCheckpointPublisher verifies the current anchor, publishes a newer head or refreshes an unchanged head, and verifies the result. It refuses to initialize a missing anchor; initial provisioning is a separate operator action.

Strict API runtimes expose GET /health/ready. The route rechecks audit chain integrity and checkpoint freshness on every request, returns 200 only for a valid anchor, and returns a generic 503 without internal details otherwise. It is an audit-integrity readiness signal, not a complete application health check. Production deployment must use an independently administered durable anchor with monotonic publication and separate access controls; in-memory anchors are test-only.
