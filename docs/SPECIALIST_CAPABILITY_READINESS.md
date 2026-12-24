# Specialist capability readiness

The 100-entry specialist capability catalog is a roadmap, not a count of
deployed agents. Catalog descriptions, prompts, and generated text do not prove
that a capability can perform its advertised work.

Use `automation.capability_readiness.build_capability_readiness_report` to
publish a fail-closed readiness view. A capability is reported as validated
only when the trusted runtime integration supplies all five independent
assertions:

1. A real runtime handler is registered.
2. Its permissions are scoped and enforced.
3. Execution is audited.
4. Its capability-specific acceptance suite has passed.
5. It can perform the real side effect promised by the capability.

A registered text-only coding handler is not an executable software engineer.
A generated patch proposal is not a changed file; a test plan is not a test run.
The report evaluates evidence supplied by its caller; it does not independently
discover or authenticate that evidence. Production wiring must therefore source
these assertions from trusted deployment and CI systems, not user prompts or
catalog metadata.

## Current worker boundary

The specialist capability catalog describes intended roles. Provider-backed
text generation alone must not be represented as repository modification,
command execution, or test-running.

## Acceptance criteria for an executable coding specialist

Before enabling repository-writing or command-executing capabilities, provide
a separately permissioned execution adapter that can:

- read and modify only an authorized workspace;
- use an isolated worktree or equivalent sandbox;
- run allowlisted tests with time, CPU, memory, and output limits;
- capture diffs, test output, exit status, and artifact hashes;
- reject path traversal and symlink escapes;
- require human approval for external side effects and protected branches;
- preserve task provenance and append-only audit events; and
- discard failed or unapproved workspaces safely.

A coding capability is validated only after end-to-end acceptance tests prove
these properties against the actual execution adapter.
