# Agent orchestration

## Status

`core/agent_orchestration.py` provides a bounded orchestration primitive. It is **not yet wired into the default Yuki runtime, CLI, desktop UI, or model-guided task loop**. Registered handlers are trusted in-process Python callbacks, not isolated agents or independently running LLMs.

## Contracts

- `AgentRegistry` registers named specialists with one or more explicit capabilities. Production construction should use `AgentRegistry.from_config(agents, config)`, which requires every handler name to appear in the explicit `agent_allowlist` setting. An empty allow-list authorizes no agents. The lower-level constructor without an allow-list remains available for trusted in-process tests and controlled embedding; it must not be used as the production registration path.
- A capability may have only one owner when it is resolved. Ambiguous ownership fails closed.
- One specialist must provide every capability requested by a task. The orchestrator does not silently split a task across handlers.
- `AgentOrchestrator` accepts only `PlanTask` objects validated by `Planner.validate_tasks`.
- Plans are limited to ten tasks by default, have unique IDs, and must form an acyclic dependency graph.
- Tasks run sequentially in stable plan order. No background workers, parallel fan-out, recursive agent spawning, or hidden model calls are started.
- Each task marked `requires_approval=True` needs a fresh positive `PermissionGate` decision immediately before its handler is invoked. The request carries the exact task ID, agent name, action, and risk so the approver can make a task-scoped decision. Missing approvers and denied requests fail closed. An optional audit sink receives structured decision events without task descriptions or free-form reasons; if audit persistence fails, approval fails closed and the handler is not invoked.
- A task can consume results only from its declared completed dependencies.
- A missing specialist, ambiguous capability, denied approval, or handler exception stops the plan. Exception details are sanitized in the result.

## Security boundaries

Agent registration is a trust decision: a handler executes Python in Yuki's process with Yuki's permissions. This module is not a sandbox. Do not register downloaded, user-supplied, or otherwise unreviewed code.

The orchestrator re-checks that the selected handler still owns every requested capability immediately before invocation. It also enforces a configurable per-agent task quota (default five per execution, never greater than the plan-wide limit). An optional security audit sink receives bounded structured events before and after handler execution; if the pre-invocation audit write fails, the handler is not invoked. If the post-invocation write fails, the task is marked failed, but any side effects already performed by the handler cannot be rolled back. Audit sinks should persist events durably and redact or restrict access to identifiers as appropriate.

The approval gate is a policy checkpoint, not process isolation. High-risk handlers still require their own least-privilege interfaces and operating-system isolation. The orchestrator does not grant a capability merely because a task requests it. The optional audit hook and task quota do not create an OS sandbox, network policy, or hard execution timeout. Handlers run synchronously in-process; a deadline is checked only between tasks. For untrusted handlers, use a separate worker process/container with OS-enforced filesystem, network, CPU, memory, and wall-clock limits.

The orchestrator validates every handler result before marking its task complete or exposing it to dependent tasks. Results must use exact built-in JSON types (`null`, booleans, bounded integers, finite floats, strings, lists, and dictionaries with string keys). Tuples, sets, custom objects, non-finite numbers, invalid Unicode, and circular references are rejected. The default limits are 64 KiB of compact UTF-8 JSON, nesting depth 8, and 1,000 visited values. Invalid output fails the task with a sanitized reason and stops the plan. The validated result is detached through a JSON round trip; callers must still apply context-specific escaping and authorization before displaying or persisting it.

## Integration gates

Before connecting this primitive to the runtime:

1. Wire `agent_allowlist` into production registry construction and review capability ownership before startup.
2. Connect the permission gate's structured audit sink to durable audit storage; audit write failure must continue to fail closed.
3. Add result size/type limits and structured, schema-validated outputs.
4. Cancellation and monotonic deadlines are checked at task boundaries only; they cannot interrupt a handler already running.
5. The optional SQLite `AgentTaskStore` persists bounded lifecycle metadata and validated JSON results. Supply a caller-stable `execution_id` to deduplicate retries; generated IDs are unique but cannot deduplicate a caller retry. Reusing an ID with a different task-ID set is rejected.
6. Call `recover_interrupted()` during startup to mark stale running tasks failed with a manual-retry-required reason. The store never automatically replays handlers because external side effects may already have occurred. SQLite is a single-host journal, not a distributed queue or multi-worker lease system; protect the database file with OS permissions and backups.
6. Test the complete runtime path, CLI/desktop parity, denial behavior, audit persistence, and clean installation.
7. The task journal exposes paginated execution summaries, per-execution lifecycle events, and a SQLite integrity health check. Summaries omit result payloads; event details should still be treated as operational data and access-controlled.
8. A retry must be a new execution ID. Call prepare_retry only after a fresh authorization decision, provide an attributable approved_by value, and select only failed or other non-completed terminal tasks. The original execution remains unchanged; callers must construct and validate a safe retry plan and re-evaluate dependencies and approvals. This API records the approved retry request; it does not itself run tasks.

The intended scaling model is a catalogue of many lightweight specialist definitions with a small number of active executions—not 100 permanently running heavyweight model processes.
