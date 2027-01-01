# Agent orchestration

## Status

`core/agent_orchestration.py` provides a bounded orchestration primitive. It is **not yet wired into the default Yuki runtime, CLI, desktop UI, or model-guided task loop**. Registered handlers are trusted in-process Python callbacks, not isolated agents or independently running LLMs.

## Contracts

- `AgentRegistry` registers named specialists with one or more explicit capabilities.
- A capability may have only one owner when it is resolved. Ambiguous ownership fails closed.
- One specialist must provide every capability requested by a task. The orchestrator does not silently split a task across handlers.
- `AgentOrchestrator` accepts only `PlanTask` objects validated by `Planner.validate_tasks`.
- Plans are limited to ten tasks by default, have unique IDs, and must form an acyclic dependency graph.
- Tasks run sequentially in stable plan order. No background workers, parallel fan-out, recursive agent spawning, or hidden model calls are started.
- Every handler invocation requires a fresh positive `PermissionGate` decision immediately before execution, regardless of the planner-supplied `requires_approval` flag. The approval action is bound to the agent, task ID, description, requested capabilities, dependencies and approval flag using a SHA-256 fingerprint; raw task text is not copied into the approval reason. Missing approvers and denied requests fail closed.
- A task can consume results only from its declared completed dependencies.
- A missing specialist, ambiguous capability, denied approval, or handler exception stops the plan. Exception details are sanitized in the result.

## Security boundaries

Agent registration is a trust decision: a handler executes Python in Yuki's process with Yuki's permissions. This module is not a sandbox. Do not register downloaded, user-supplied, or otherwise unreviewed code.

The approval gate is a policy checkpoint, not process isolation. High-risk handlers still require their own least-privilege interfaces and operating-system isolation. The orchestrator does not grant a capability merely because a task requests it.

The handler result is validated through `validate_agent_result` before it is made available to dependent tasks. Only bounded, detached JSON values are accepted (64 KiB, depth 8 and 1,000 visited values by default); custom Python objects, non-finite numbers, invalid keys, cycles and oversized results fail the plan closed.

## Integration gates

Before connecting this primitive to the runtime:

1. The configuration schema now exposes `agent_allowlist` (empty by default), and `AgentRegistry.from_config` enforces it at registration time. This constrains which reviewed in-process handlers may be registered; it does not itself wire the orchestrator into the default runtime or create a sandbox.
2. Persist approval decisions in the durable audit system and verify that the same task-contract fingerprint is shown to the human approver.
3. Add task-specific output schemas where a specialist's contract requires more than bounded generic JSON.
4. Add cancellation and execution deadlines for handlers that support cooperative cancellation.
5. Add a durable task store only when restart recovery is required; do not introduce a queue service for an in-process MVP without measured need.
6. Test the complete runtime path, CLI/desktop parity, denial behavior, audit persistence, and clean installation.

The intended scaling model is a catalogue of many lightweight specialist definitions with a small number of active executions—not 100 permanently running heavyweight model processes.
