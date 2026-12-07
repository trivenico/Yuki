# Coding task specialist orchestration

`CodingTaskOrchestrator` bridges an authenticated owner's coding-task draft
to the existing specialist-agent coordinator. It is an internal application
service, not a public route or an alternate authorization mechanism.

## Flow

1. Load the coding task through `CodingTaskStore.get_for_owner`; foreign and
   legacy unowned tasks are indistinguishable from missing tasks.
2. Require the task to remain a draft and contain a non-empty bounded plan.
3. Convert each plan step into a specialist subtask using a capability tuple
   supplied by trusted application configuration (default: `coding`).
4. Preserve the plan's order as a dependency chain. Later steps remain
   undispatched until earlier task runs succeed.
5. Set `requires_approval=True` on every specialist subtask.
6. Submit and advance using a stable key derived from task ID and task version.
   Repeating the request for the same version returns the same agent plan.

The coordinator independently checks `agent:plan` and `agent:dispatch`
authorization. The task runtime separately enforces task creation, read,
approval, and worker permissions. This adapter does not elevate either
principal or service identity. It does not add these permissions to the built-in
`user` role; production API wiring must explicitly grant the intended principal
both agent-planning and task-creation permissions through the trusted policy.

## Safety boundaries

Specialists receive the task goal and step descriptions as untrusted prompt
material. They may produce bounded text artifacts only through the existing
specialist worker. This bridge does not execute generated code, apply patches,
run shell commands, change workspace files, or approve workflow runs.

A queued specialist run remains subject to the workflow's approval gate. Human
approval and the existing approved coding execution path remain mandatory before
any code execution. SQLite remains single-host/local-filesystem storage; this
bridge does not introduce distributed locking or exactly-once external effects.
