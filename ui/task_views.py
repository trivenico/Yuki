"""Safe, metadata-only views over the authorized task runtime."""

from __future__ import annotations


def render_task_summaries(runtime, actor_id: str, *, limit: int = 50) -> str:
    """Render task metadata only; never include prompts, results, or payloads."""
    if runtime is None or not isinstance(actor_id, str) or not actor_id.strip():
        raise ValueError("an authorized task runtime and actor are required.")
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("limit must be between 1 and 100.")
    summaries = runtime.list_task_summaries(actor_id=actor_id, limit=limit)
    if not summaries:
        return "No tasks found."
    lines = ["Recent tasks:"]
    for item in summaries:
        owner = item.lease_owner or "unassigned"
        lines.append(
            f"{item.task_id} | {item.state} | {item.name} | "
            f"worker={owner} | version={item.version} | updated={item.updated_at}"
        )
    return "\n".join(lines)


def render_task_events(
    runtime, actor_id: str, task_id: str, *, after_sequence: int = 0, limit: int = 50,
) -> str:
    """Render event metadata only; event payloads may contain private task data."""
    if runtime is None or not isinstance(actor_id, str) or not actor_id.strip():
        raise ValueError("an authorized task runtime and actor are required.")
    if not isinstance(task_id, str) or not task_id.strip() or len(task_id) > 200:
        raise ValueError("task_id must be non-empty bounded text.")
    if type(after_sequence) is not int or after_sequence < 0:
        raise ValueError("after_sequence must be a non-negative integer.")
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("limit must be between 1 and 100.")
    events = runtime.events(
        actor_id=actor_id, task_id=task_id,
        after_sequence=after_sequence, limit=limit,
    )
    if not events:
        return "No new task events."
    lines = [f"Events for {task_id}:"]
    for event in events:
        lines.append(f"#{event.sequence} | {event.kind} | {event.created_at}")
    lines.append(f"Next cursor: {events[-1].sequence}")
    return "\n".join(lines)


def render_agent_plans(coordinator, actor_id: str, *, limit: int = 25) -> str:
    """Render owner-authorized plan and specialist status without task payloads."""
    if coordinator is None or not isinstance(actor_id, str) or not actor_id.strip():
        raise ValueError("an authorized agent coordinator and actor are required.")
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("limit must be between 1 and 100.")
    plans = coordinator.list_plans(actor_id=actor_id, limit=limit)
    if not plans:
        return "No agent plans found."
    lines = ["JARVIS delegation plans:"]
    for plan in plans:
        counts = {}
        for subtask in plan.subtasks:
            counts[subtask.status] = counts.get(subtask.status, 0) + 1
        summary = ", ".join(f"{state}={count}" for state, count in sorted(counts.items()))
        lines.append(f"{plan.plan_id} | tasks={len(plan.subtasks)} | {summary or 'no tasks'}")
    return "\n".join(lines)


def render_agent_plan(coordinator, actor_id: str, plan_id: str) -> str:
    """Render specialist assignment, approval, dependency, and evidence metadata."""
    if coordinator is None or not isinstance(actor_id, str) or not actor_id.strip():
        raise ValueError("an authorized agent coordinator and actor are required.")
    if not isinstance(plan_id, str) or not plan_id.strip() or len(plan_id) > 100:
        raise ValueError("plan_id must be non-empty bounded text.")
    plan = coordinator.get_plan(actor_id=actor_id, plan_id=plan_id)
    lines = [f"Delegation plan {plan.plan_id}:"]
    for item in plan.subtasks:
        lines.append(
            f"{item.subtask_id} | specialist={item.agent_id} | status={item.status} | "
            f"approval={'required' if item.requires_approval else 'not-required'} | "
            f"task={item.task_id or 'not-created'}"
        )
        lines.append(
            f"  capabilities={','.join(item.required_capabilities) or 'none'} | "
            f"permissions={','.join(item.required_permissions) or 'none'} | "
            f"depends_on={','.join(item.depends_on) or 'none'}"
        )
        lines.append(
            f"  evidence={item.verification_status or 'not-configured'}"
        )
    return "\n".join(lines)


def render_mission_timeline(coordinator, actor_id: str, plan_id: str, *, limit: int = 50) -> str:
    """Render redacted, owner-authorized mission event metadata."""
    if coordinator is None or not isinstance(actor_id, str) or not actor_id.strip():
        raise ValueError("an authorized agent coordinator and actor are required.")
    events = coordinator.mission_timeline(actor_id=actor_id, plan_id=plan_id, limit=limit)
    if not events:
        return "No mission events found."
    lines = [f"Mission timeline {plan_id} (newest {len(events)} events):"]
    for item in events:
        retry = f" | retry_of={item['retry_of']}" if item.get("retry_of") else ""
        lines.append(
            f"{item['created_at']} | {item['subtask_id']} | {item['kind']} | "
            f"task={item['task_id']} | seq={item['sequence']}{retry}"
        )
    return "\n".join(lines)


def render_jarvis_overview(coordinator, actor_id: str, *, limit: int = 25) -> str:
    """Render bounded executive mission status without private task content."""
    if coordinator is None or not isinstance(actor_id, str) or not actor_id.strip():
        raise ValueError("an authorized agent coordinator and actor are required.")
    report = coordinator.executive_overview(actor_id=actor_id, limit=limit)
    lines = ["JARVIS executive overview (read-only):"]
    if not report["plans"]:
        lines.append("No active or recent missions.")
    for plan in report["plans"]:
        counts = ", ".join(
            f"{key}={value}" for key, value in sorted(plan["status_counts"].items())
        ) or "no subtasks"
        lines.append(f"{plan['plan_id']} | subtasks={plan['subtask_count']} | {counts}")
    lines.append("Needs attention:")
    if not report["attention"]:
        lines.append("Nothing currently requires attention.")
    for item in report["attention"]:
        task = f" | task={item['task_id']}@v{item['task_version']}" if item["task_id"] else ""
        blocker = f" | blocked_by={item['blocking_subtask_id']}" if item["blocking_subtask_id"] else ""
        lines.append(
            f"{item['plan_id']} / {item['subtask_id']} | {item['status']} | "
            f"{item['reason_code']} | next={item['recommended_action']}{blocker}{task}"
        )
    totals = ", ".join(f"{key}={value}" for key, value in sorted(report["summary"].items()))
    lines.append(f"Totals: {totals or 'no subtasks'}")
    lines.append("No actions were taken.")
    return "\n".join(lines)


def render_specialist_operations(coordinator, actor_id: str, *, plan_limit: int = 50) -> str:
    """Render registered specialists and owner-scoped mission workload."""
    if coordinator is None or not isinstance(actor_id, str) or not actor_id.strip():
        raise ValueError("an authorized agent coordinator and actor are required.")
    report = coordinator.specialist_operations(actor_id=actor_id, plan_limit=plan_limit)
    lines = ["JARVIS specialist operations (read-only):"]
    if not report["specialists"]:
        lines.append("No specialists are registered.")
    for item in report["specialists"]:
        workload = ", ".join(
            f"{key}={value}" for key, value in sorted(item["workload"].items()) if value
        ) or "no mission workload"
        state = "enabled" if item["enabled"] else "disabled"
        capabilities = ", ".join(item["capabilities"]) or "none"
        performance = item["performance"]
        success_rate = performance["completion_success_rate"]
        verification_rate = performance["evidence_verification_rate"]
        success_label = "n/a" if success_rate is None else "{:.0%}".format(success_rate)
        verification_label = "n/a" if verification_rate is None else "{:.0%}".format(verification_rate)
        lines.append(
            "{} | {} | {} | capabilities={} | {} | success={} (n={}) | verified={}".format(
                item["agent_id"], item["name"], state, capabilities, workload,
                success_label, performance["terminal_sample_size"], verification_label,
            )
        )
    lines.append(
        f"Workload scope: {report['workload_scope']} "
        f"({report['plan_count']} of up to {report['plan_limit']} recent plans)."
    )
    lines.append("No tasks were dispatched or changed.")
    return "\n".join(lines)


def render_mission_diagnostics(coordinator, actor_id: str, plan_id: str) -> str:
    """Render fixed, redacted reason codes and recommendations for a mission."""
    if coordinator is None or not isinstance(actor_id, str) or not actor_id.strip():
        raise ValueError("an authorized agent coordinator and actor are required.")
    report = coordinator.diagnose_plan(actor_id=actor_id, plan_id=plan_id)
    lines = [f"Mission diagnosis {report['plan_id']} (read-only):"]
    for item in report["diagnoses"]:
        blocker = f" | blocked_by={item['blocking_subtask_id']}" if item.get("blocking_subtask_id") else ""
        task = f" | task={item['task_id']}@v{item['task_version']}" if item.get("task_id") else ""
        lines.append(
            f"{item['subtask_id']} | {item['status']} | {item['reason_code']}"
            f" | next={item['recommended_action']}{blocker}{task}"
        )
    summary = ", ".join(f"{key}={value}" for key, value in sorted(report["summary"].items()))
    lines.append(f"Summary: {summary or 'no subtasks'}")
    lines.append("No actions were taken.")
    return "\n".join(lines)
