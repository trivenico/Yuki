# Specialist capability readiness

The 100-entry capability catalog is a roadmap, not a count of deployed agents.
Every catalog entry defaults to planned and not_implemented. Provider prompts
and text-generation handlers are not proof that an agent can perform real work.

Use automation.capability_readiness.build_capability_readiness_report to publish
an evidence-based readiness view. A capability is validated only when all five
independent proofs exist:

1. A real runtime handler is registered.
2. Its permissions are scoped and enforced.
3. Execution is audited.
4. Its capability-specific acceptance suite has passed.
5. It can perform the real side effect promised by the capability.

A registered text-only coding handler is not an executable software engineer.
It may be reported as registered, but cannot be validated for repository
modification, command execution, or test-running. A generated proposal is not
a changed file; a test plan is not a test run.

The report fails closed. Missing evidence leaves an entry planned or registered,
and unknown capability IDs are rejected. CI evidence must be supplied by a
trusted deployment/quality-gate integration; this module does not pretend to
discover runtime state by inspecting prompts or catalog descriptions.

## Current worker boundary

The existing SpecialistTaskWorker persists bounded text artifacts. Its
provider-backed coding and testing roles explicitly do not execute code, modify
the workspace, or run commands. Those are useful assistant functions, but they
must not be presented as fully operational engineering agents.

## Acceptance criteria for a real coding specialist

Before enabling coding capability, build a separately permissioned execution
adapter that can:
- read and modify only an authorized workspace;
- create an isolated branch/worktree or equivalent sandbox;
- run allowlisted tests with time, CPU, memory, and output limits;
- capture diffs, test output, exit status, and artifact hashes;
- reject path traversal and symlink escapes;
- require human approval for external side effects and protected branches;
- preserve task provenance and append-only audit events;
- roll back or discard failed or unapproved workspaces.

A coding agent is validated only after end-to-end acceptance tests prove these
properties against the actual execution adapter.
