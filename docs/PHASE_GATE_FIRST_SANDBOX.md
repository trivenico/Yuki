# Gate-first sandbox execution: implementation gate

## Decision

The gate-first Docker executor is not an enabled execution backend. The orchestration prototype must not be treated as production-ready until the trusted gate executable and host authorization protocol exist and are independently tested.

The Docker lifecycle client and post-execution monitor are low-level components only. They do not authorize a workload, prove that an approved process ran, or provide a complete security boundary. `SandboxExecutionProfile` and `SandboxExecutionResult` are contracts, not an execution backend or security attestation. There is no direct-command fallback.

## Missing prerequisites

The executor imports two absent security-critical components: `core.execution_gate_session` and `core.execution_gate_docker`. Repository history and tree contain no gate executable, protocol implementation, or protocol specification. Implementing a host session without a gate peer would simulate authorization and could mislabel an unverified process as approved. A stub that merely makes imports succeed is not acceptable.

## Protocol requirements before implementation

A reviewed protocol ADR and threat model must define:

1. Trusted gate executable and image identity pinned by immutable digest.
2. Fresh, single-use challenge binding host session, immutable container ID, task/run ID, execution-spec digest, policy digest, and gate instance.
3. Authenticated peer identity using OS-enforced credentials or an equivalently strong mechanism; a path or self-reported PID is insufficient.
4. Authorization ordering: attach the process observer before releasing authorization; no workload may launch before authenticated authorization.
5. Exec evidence that proves the actual process transition and executable identity; Docker start or socket success alone is not proof.
6. Replay, substitution, cross-container, cross-task, malformed, and out-of-order message rejection.
7. Explicit bounds for handshake, execution, logs, output, cancellation, lease loss, and cleanup.
8. Fail-closed handling for daemon errors, OOM, observer loss, protocol errors, and uncertain termination.
9. Bounded audit receipts containing identifiers and digests, never prompts, secrets, environment values, or raw authorization material.
10. Adversarial tests for replay, peer spoofing, container substitution, early exec, observer/cancellation races, OOM, output overflow, daemon interruption, and cleanup failure.

The transport and wire format are intentionally unspecified until the threat model is reviewed.

## PostgreSQL migration follow-up

The PostgreSQL conversation adapter currently performs idempotent inline schema initialization; versioned migrations are not implemented. Before adding a migration runner:

- review the full current schema and capture it as a real baseline migration;
- define database roles, transaction boundaries, advisory locking, and safe adoption of existing databases;
- define checksum/history drift, upgrade, rollback, and interrupted-migration behavior;
- test supported PostgreSQL versions with a real database service;
- wire the adapter to the runner and document backup/deployment procedures.

Do not invent empty migrations to satisfy an unsupported fixed-count test.

## Release status

Gate-first sandbox execution remains blocked and must not be advertised as production-ready. PostgreSQL versioned migrations remain unimplemented. Neither is a release-readiness claim.
