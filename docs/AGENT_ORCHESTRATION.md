# Agent orchestration

## Status

`core/agent_orchestration.py` provides a bounded orchestration primitive. It is **not yet wired into the default Yuki runtime, CLI, desktop UI, or model-guided task loop**. Registered handlers are trusted in-process Python callbacks, not isolated agents or independently running LLMs.

## Contracts

- `AgentRegistry` registers named specialists with one or more explicit capabilities. Production construction should use `AgentRegistry.from_config(agents, config)`, which requires each registered handler name to appear in the explicit `agent_allowlist` setting. An empty allow-list authorizes no agents. The lower-level constructor without an allow-list remains available for trusted in-process tests and controlled embedding; it must not be used as the production registration path.
- A capability may have only one owner when it is resolved. Ambiguous ownership fails closed.
- One specialist must provide every capability requested by a task. The orchestrator does not silently split a task across handlers.
- `AgentOrchestrator` accepts only `PlanTask` objects validated by `Planner.validate_tasks`.
- Plans are limited to ten tasks by default, have unique IDs, and must form an acyclic dependency graph.
- Tasks run sequentially in stable plan order. No background workers, parallel fan-out, recursive agent spawning, or hidden model calls are started.
- Each task marked `requires_approval=True` needs a fresh positive `PermissionGate` decision immediately before its handler is invoked. The approval action is bound to the agent, task ID, description, requested capabilities, dependencies and approval flag using a SHA-256 fingerprint; the raw task description is not copied into the approval reason. Missing approvers and denied requests fail closed.
- A task can consume results only from its declared completed dependencies.
- A missing specialist, ambiguous capability, denied approval, or handler exception stops the plan. Exception details are sanitized in the result.

## Security boundaries

Agent registration is a trust decision: a handler executes Python in Yuki's process with Yuki's permissions. This module is not a sandbox. Do not register downloaded, user-supplied, or otherwise unreviewed code.

The approval gate is a policy checkpoint, not process isolation. High-risk handlers still require their own least-privilege interfaces and operating-system isolation. The orchestrator does not grant a capability merely because a task requests it.

The orchestrator validates every handler result before marking its task complete or exposing it to dependent tasks. Results must use exact built-in JSON types (`null`, booleans, bounded integers, finite floats, strings, lists, and dictionaries with string keys). Tuples, sets, custom objects, non-finite numbers, invalid Unicode, and circular references are rejected. The default limits are 64 KiB of compact UTF-8 JSON, nesting depth 8, and 1,000 visited values. Invalid output fails the task with a sanitized reason and stops the plan. The validated result is detached through a JSON round trip; callers must still apply context-specific escaping and authorization before displaying or persisting it.

Every specialist handler invocation requires a fresh approval decision bound to the exact agent, task ID, description, capabilities and dependencies. A plan's `requires_approval` field is descriptive metadata only; setting it to `false` cannot waive the execution gate. The permission gate fails closed when no approver is configured or the callback errors.

## Integration gates

Before connecting this primitive to the runtime:

1. Review the configured `agent_allowlist` and capability ownership before startup.
2. Bind approvals to a stable task/agent/action summary and record decisions in the existing audit system.
3. Add result size/type limits and structured, schema-validated outputs.
4. Add cancellation and execution deadlines for handlers that support cooperative cancellation.
5. Add a durable task store only when restart recovery is required; do not introduce a queue service for an in-process MVP without measured need.
6. Test the complete runtime path, CLI/desktop parity, denial behavior, audit persistence, and clean installation.

The intended scaling model is a catalogue of many lightweight specialist definitions with a small number of active executions—not 100 permanently running heavyweight model processes.


The `agent_allowlist` setting is consumed only by this in-process `AgentRegistry.from_config` construction path. It is not a substitute for the web-approved manifest/activation registry used by the production local Brain worker path, and it does not grant execution authority by itself. The default remains an empty allow-list. Do not claim the standalone orchestrator is active in Yuki's runtime until an explicit application composition path constructs it with this setting and the required approval/audit controls.
