# Task invocation fencing

`TaskInvocationGuard` is a host-owned, fail-closed fence for side effects performed on behalf of a claimed TaskRuntime task. Construct it only from the successful claim's exact task ID, worker ID, and attempt number.

For local tools, wrap the existing trusted policy with `TaskInvocationPolicy` and pass the wrapper as `TaskToolboxSession(trusted_policy=...)`. The wrapper re-reads the authorized TaskRuntime record on every tool authorization, checks that the task is still running, the same worker and attempt still own it, and the lease has not expired; only then does it consult the existing trusted tool policy. It does not replace that policy.

For MCP tools, pass the same guard as `MCPTaskToolboxSession(invocation_guard=...)`. The MCP adapter evaluates it immediately before every remote invocation. MCPHTTPClient remains responsible for owner approval, policy revision fencing, OAuth, and durable audit.

The guard requires the service actor to have `task:read` access to the exact task. `TaskRecord` does not carry an owner/tenant field; the host's `TaskRuntime` authorization callback must therefore enforce the intended owner/tenant boundary for this service actor and task ID before returning the record. Bind the harness and guard to the authenticated task owner in trusted host code, never from model output or task arguments. A runtime read failure, malformed/naive lease timestamp, cancellation callback failure, cancellation, lease expiry, task transition, or claim-attempt change denies the invocation.

Example host composition:

```python
guard = TaskInvocationGuard(
    runtime,
    service_actor_id=service_actor_id,
    task_id=claimed.run_id,
    worker_id=worker_id,
    expected_attempts=claimed.attempts,
    cancellation_requested=host_cancellation_requested,
)
local_policy = TaskInvocationPolicy(guard, existing_trusted_policy)
local_session = TaskToolboxSession(
    harness, toolbox_registry, trusted_policy=local_policy,
    mcp_sessions=(MCPTaskToolboxSession(
        harness, provider_id=provider_id, client=mcp_client,
        tool_definitions=reviewed_mcp_definitions,
        invocation_guard=guard,
    ),),
)
```

Tool batches are sequential, not transactional. If a later call is fenced, earlier successful side effects are not rolled back. Do not automatically replay a partially executed batch; reconcile its evidence and side effects first. The adapter remains opt-in; existing text-only specialist workers are unchanged.

## Tenant task-aware agent-loop composition

The opt-in `automation.task_agent_handler.TaskAgentHandler` composes the tenant-scoped path:

1. `TenantSpecialistTaskWorker` claims one owner-scoped approved task and creates a `TenantTaskRuntime` bound to that owner, task, and worker.
2. The handler re-reads the authoritative task and verifies its running state, lease owner, and attempt number.
3. It creates one `TaskInvocationGuard` from that exact claim. The trusted `harness_factory` must return a `TaskHarness` for the same task; the trusted `toolbox_factory` must return a `TaskToolboxSession` that holds the exact same harness and guard objects.
4. `AgentExecutionLoop` applies the harness budgets and tool scope. Local tool calls pass through `TaskInvocationPolicy`, which rechecks the current tenant task lease and the trusted tool policy immediately before each handler invocation. Optional MCP sessions must be built with the same harness and guard and retain their own approval and remote policy checks.
5. The handler accepts a result only after a completed loop and one final live-lease check. The tenant worker then re-reads authoritative state and completes only while the same worker still owns the task.

The tenant worker renews the lease while a provider-backed handler runs. Provider calls are synchronous: cancellation and lease loss are observed between model turns and before each tool side effect, not by forcibly interrupting an in-flight HTTP request. Provider transport timeouts therefore remain mandatory. If lease renewal fails, the worker leaves the task for explicit expiry recovery rather than committing a late success or failure.

This adapter is explicitly opt-in through trusted host construction of `TaskAgentHandler` instances and `build_tenant_task_agent_worker`. The default text-only worker remains unchanged. This composition does not itself provision a sandbox, configure production tools, grant MCP access, or enable unattended execution. Do not enable it until host authorization, sandboxing, audit persistence, provider timeouts, and the exact-head CI matrix are verified.

A lease fence is not a transaction. If a tool batch partially executes before a later call is fenced, earlier side effects remain and require reconciliation; automatic replay is unsafe.
