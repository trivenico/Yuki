"""Fail-closed local composition for the durable task execution runtime.

The factory builds durable stores and a deny-all tool boundary. It does not
start workers, claim tasks, or enable external tool execution; the CLI host
must explicitly supervise calls to run_once().
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from core.agent_execution_loop import AgentExecutionLoop
from core.guarded_tool_runtime import GuardedToolRuntime
from core.structured_tool_protocol import StructuredToolProtocol
from core.task_execution_runtime import TaskExecutionRuntime
from core.local_task_plan_handlers import build_local_task_plan_registry
from core.task_tool_audit import SQLiteTaskToolAuditLog
from core.tool_execution_ledger import SQLiteToolExecutionLedger
from providers.agent_adapter import ProviderAgentAdapter
from yuki_agent_runtime import TaskStore


class _DenyAllTaskTools:
    """No task tool is executable until a reviewed local registry is supplied."""

    def authorize_tool(self, name: str) -> bool:
        return False


def build_local_task_execution_runtime(
    config: dict[str, Any],
    provider: Any,
    *,
    worker_id: str = "yuki-local-cli",
) -> TaskExecutionRuntime:
    """Compose one persistent task worker with shared stores and no tools."""
    if not isinstance(config, dict):
        raise TypeError("config must be a dictionary.")
    if provider is None:
        raise ValueError("provider is required.")
    workspace = Path(config["workspace"]).expanduser().resolve()
    workspace.mkdir(parents=True, exist_ok=True)

    task_store = TaskStore(workspace / "agent_tasks.sqlite3")
    ledger = SQLiteToolExecutionLedger(str(workspace / "task_tool_execution.sqlite3"))
    audit = SQLiteTaskToolAuditLog(str(workspace / "task_tool_audit.sqlite3"))
    protocol = StructuredToolProtocol(GuardedToolRuntime({}, _DenyAllTaskTools()))
    model = ProviderAgentAdapter(provider)
    max_turns = config.get("max_agent_steps", 8)
    loop = AgentExecutionLoop(model, protocol, max_model_turns=max_turns)

    task_plan_handlers, task_plan_capabilities = build_local_task_plan_registry()

    try:
        return TaskExecutionRuntime(
            task_store=task_store,
            execution_ledger=ledger,
            audit_log=audit,
            tool_protocol=protocol,
            agent_loop=loop,
            tool_definitions=[],
            task_plan_handlers=task_plan_handlers,
            task_plan_capabilities=task_plan_capabilities,
            worker_id=worker_id,
            system_text=(
                "You are Yuki's local durable task worker. Complete the task using "
                "reasoning only. No tools are available; never claim to have changed "
                "files, accounts, services, or external systems."
            ),
        )
    except Exception:
        close = getattr(task_store, "close", None)
        if callable(close):
            close()
        raise
