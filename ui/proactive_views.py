"""Owner-scoped, explicit operator views for proactive alerts."""
from __future__ import annotations

from collections.abc import Callable

from core.proactive_alerts import ProactiveAlertStore
from core.proactive_task_events import ProactiveTaskEventMonitor


def _authorize(authorize: Callable[[str, str], bool] | None, actor_id: str, action: str) -> None:
    if not isinstance(actor_id, str) or not actor_id.strip() or len(actor_id) > 200:
        raise ValueError("a bounded authenticated operator identity is required.")
    if not callable(authorize):
        raise PermissionError("proactive alert authorization is unavailable.")
    try:
        allowed = authorize(actor_id.strip(), action)
    except Exception:
        allowed = False
    if allowed is not True:
        raise PermissionError("proactive alert operation is not authorized.")


def render_proactive_alerts(
    store: ProactiveAlertStore, actor_id: str, *,
    authorize: Callable[[str, str], bool] | None, limit: int = 50,
) -> str:
    """Render alert metadata only; never expose notification payloads or audit secrets."""
    if not isinstance(store, ProactiveAlertStore):
        raise TypeError("a configured ProactiveAlertStore is required.")
    _authorize(authorize, actor_id, "proactive_alerts:read")
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("limit must be between 1 and 100.")
    rows = store.recent(owner_id=actor_id.strip(), limit=limit)
    if not rows:
        return "No proactive alerts."
    lines = ["Recent proactive alerts:"]
    for row in rows:
        lines.append(
            f"{row['alert_id']} | {row['status']} | {row['category']} | "
            f"{row['subject']} | occurrences={row['occurrence_count']} | "
            f"version={row['version']} | last_seen={row['last_seen']}"
        )
    return "\n".join(lines)


def scan_proactive_task_events(
    monitor: ProactiveTaskEventMonitor, actor_id: str, *,
    authorize: Callable[[str, str], bool] | None,
) -> str:
    """Run one bounded, owner-scoped scan after explicit operator authorization."""
    if not isinstance(monitor, ProactiveTaskEventMonitor):
        raise TypeError("a configured ProactiveTaskEventMonitor is required.")
    _authorize(authorize, actor_id, "proactive_alerts:scan")
    report = monitor.run_once(actor_id=actor_id.strip())
    return (
        f"Task event scan complete: tasks={report.scanned_tasks}, "
        f"events={report.scanned_events}, alerts_created={report.alerts_created}, "
        f"notifications_queued={report.notification_events_queued}."
    )


def transition_proactive_alert(
    store: ProactiveAlertStore, actor_id: str, action: str, alert_id: str, *,
    expected_version: int, confirmation: str,
    authorize: Callable[[str, str], bool] | None,
) -> str:
    """Apply one explicitly confirmed, version-fenced alert lifecycle transition."""
    if not isinstance(store, ProactiveAlertStore):
        raise TypeError("a configured ProactiveAlertStore is required.")
    targets = {"ack": ("acknowledged", "ACKNOWLEDGE"), "resolve": ("resolved", "RESOLVE")}
    if action not in targets:
        raise ValueError("action must be ack or resolve.")
    target, required_confirmation = targets[action]
    if confirmation != required_confirmation:
        raise ValueError("explicit alert confirmation is required.")
    _authorize(authorize, actor_id, "proactive_alerts:manage")
    method = store.acknowledge if target == "acknowledged" else store.resolve
    result = method(
        owner_id=actor_id.strip(), alert_id=alert_id, actor_id=actor_id.strip(),
        expected_version=expected_version,
    )
    return (
        f"Alert {result['alert_id']} is {result['status']} "
        f"(version {result['version']})."
    )


__all__ = ["render_proactive_alerts", "scan_proactive_task_events", "transition_proactive_alert"]
