# Declarative agent execution specifications

`automation.agent_execution_spec` provides immutable, versioned contracts for
bounded specialist work. A specification can describe a role, requested
capabilities, input/output shape, dependency IDs, approval and retry policy,
and requested resource ceilings.

The module validates structure, rejects unknown fields, bounds nested JSON
input contracts, and returns a deterministic topological ordering for a
dependency graph of at most 64 specs.

**Security boundary:** a specification is descriptive data. It does not grant
permissions, select a provider, prove that a handler exists, enforce CPU or
memory limits, approve a side effect, or execute a task. The authoritative
task runtime must independently resolve capability IDs, authorize the actor,
enforce the actual resource budget, and require the applicable approval.

The accepted retry policies are deliberately narrow. A declarative
`idempotent_only` label is not proof of idempotency; the runtime must verify
that property before any retry.

Use the module as a contract-validation layer only until it is integrated with
the durable task runtime and independently tested against its authorization
and execution adapters.
