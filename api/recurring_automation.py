"""Authenticated workspace API for durable recurring schedules."""
from __future__ import annotations

import asyncio
import json
import re
from typing import Any

from core.auth import BuiltInAuthService
from automation.recurring_job_store import (
    RecurringJobConflict, RecurringJobDenied, RecurringJobStore,
)
from automation.recurring_alerts import RecurringAlertService

_WORKSPACE = r"ws-[A-Za-z0-9_-]{20,80}"
_SCHEDULE = r"[0-9a-f]{32}"
_PREFIX = "/v1/workspaces"


class AuthenticatedRecurringAutomationAPI:
    """Schedule CRUD and safe run history; execution remains host-scheduled."""

    def __init__(self, app: Any, auth_service: BuiltInAuthService,
                 store: RecurringJobStore, alert_service: RecurringAlertService | None = None) -> None:
        if not isinstance(auth_service, BuiltInAuthService):
            raise TypeError("auth_service must be a BuiltInAuthService")
        if not isinstance(store, RecurringJobStore):
            raise TypeError("store must be a RecurringJobStore")
        if alert_service is not None and not isinstance(alert_service, RecurringAlertService):
            raise TypeError("alert_service must be a RecurringAlertService")
        if alert_service is not None and alert_service._store is not store:
            raise ValueError("alert service must use the configured recurring store")
        self.app, self.auth, self.store, self.alerts = app, auth_service, store, alert_service

    def __getattr__(self, name):
        return getattr(self.app, name)

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "/")
        if not path.startswith(_PREFIX + "/") or "/automation/recurring" not in path:
            await self.app(scope, receive, send)
            return
        user = await self._user(scope)
        if user is None:
            return await self._respond(send, 401, {"error": "authentication_required"})
        base = re.fullmatch(rf"/v1/workspaces/({_WORKSPACE})/automation/recurring", path)
        item = re.fullmatch(rf"/v1/workspaces/({_WORKSPACE})/automation/recurring/({_SCHEDULE})", path)
        action = re.fullmatch(rf"/v1/workspaces/({_WORKSPACE})/automation/recurring/({_SCHEDULE})/(pause|resume|skip-next|run-now|occurrences)", path)
        audit = re.fullmatch(rf"/v1/workspaces/({_WORKSPACE})/automation/recurring-audit", path)
        dashboard = re.fullmatch(rf"/v1/workspaces/({_WORKSPACE})/automation/recurring-dashboard", path)
        stale = re.fullmatch(rf"/v1/workspaces/({_WORKSPACE})/automation/recurring-stale", path)
        reliability = re.fullmatch(rf"/v1/workspaces/({_WORKSPACE})/automation/recurring-reliability", path)
        duration_anomalies = re.fullmatch(rf"/v1/workspaces/({_WORKSPACE})/automation/recurring-duration-anomalies", path)
        failure_patterns = re.fullmatch(rf"/v1/workspaces/({_WORKSPACE})/automation/recurring-failure-patterns", path)
        recommendation_feedback = re.fullmatch(rf"/v1/workspaces/({_WORKSPACE})/automation/recurring-recommendation-feedback", path)
        recommendation_lifecycle = re.fullmatch(rf"/v1/workspaces/({_WORKSPACE})/automation/recurring-recommendation-lifecycle", path)
        remediation_effectiveness = re.fullmatch(rf"/v1/workspaces/({_WORKSPACE})/automation/recurring-remediation-effectiveness", path)
        alert_action = re.fullmatch(rf"/v1/workspaces/({_WORKSPACE})/automation/recurring-alerts/(evaluate|alerts|events)", path)
        occurrence_action = re.fullmatch(
            rf"/v1/workspaces/({_WORKSPACE})/automation/recurring/occurrences/([0-9a-f]{{32}})/(retry|cancel)",
            path,
        )
        if not any((base, item, action, audit, dashboard, stale, reliability, duration_anomalies, failure_patterns, recommendation_feedback, recommendation_lifecycle, remediation_effectiveness, alert_action, occurrence_action)):
            return await self._respond(send, 404, {"error": "not_found"})
        method = scope.get("method", "GET").upper()
        try:
            if occurrence_action and occurrence_action.group(3) == "cancel" and method == "POST":
                payload = await self._body(receive)
                if payload:
                    return await self._respond(send, 400, {"error": "invalid_request"})
                result = await asyncio.to_thread(
                    self.store.cancel_queued_occurrence, actor=user,
                    workspace_id=occurrence_action.group(1), occurrence_id=occurrence_action.group(2),
                )
                return await self._respond(send, 200, {"occurrence": result})
            if occurrence_action and occurrence_action.group(3) == "retry" and method == "POST":
                payload = await self._body(receive)
                if payload:
                    return await self._respond(send, 400, {"error": "invalid_request"})
                key = self._header(scope, b"idempotency-key")
                if key is None:
                    return await self._respond(send, 400, {"error": "idempotency_key_required"})
                result = await asyncio.to_thread(
                    self.store.request_retry, actor=user, workspace_id=occurrence_action.group(1),
                    occurrence_id=occurrence_action.group(2), idempotency_key=key,
                )
                return await self._respond(send, 202, {"occurrence": result})
            if alert_action:
                if self.alerts is None:
                    return await self._respond(send, 503, {"error": "recurring_alerts_unavailable"})
                workspace_id, operation = alert_action.group(1), alert_action.group(2)
                if operation == "evaluate" and method == "POST":
                    payload = await self._body(receive)
                    if payload:
                        return await self._respond(send, 400, {"error": "invalid_request"})
                    result = await asyncio.to_thread(
                        self.alerts.evaluate, actor=user, workspace_id=workspace_id,
                    )
                    return await self._respond(send, 200, {"evaluation": result})
                if operation == "alerts" and method == "GET":
                    limit = self._query_int(scope, "limit", 100, 1, 200)
                    rows = await asyncio.to_thread(
                        self.alerts.list_alerts, actor=user, workspace_id=workspace_id, limit=limit,
                    )
                    return await self._respond(send, 200, {"alerts": rows})
                if operation == "events" and method == "GET":
                    limit = self._query_int(scope, "limit", 100, 1, 200)
                    rows = await asyncio.to_thread(
                        self.alerts.list_events, actor=user, workspace_id=workspace_id, limit=limit,
                    )
                    return await self._respond(send, 200, {"events": rows})
            if reliability and method == "GET":
                window_days = self._query_int(scope, "window_days", 7, 1, 30)
                min_sample = self._query_int(scope, "min_sample", 5, 3, 100)
                limit = self._query_int(scope, "limit", 100, 1, 200)
                report = await asyncio.to_thread(
                    self.store.reliability_report, actor=user,
                    workspace_id=reliability.group(1), window_days=window_days,
                    min_sample=min_sample, limit=limit,
                )
                return await self._respond(send, 200, {"reliability": report})
            if duration_anomalies and method == "GET":
                baseline_days = self._query_int(scope, "baseline_days", 14, 7, 30)
                recent_days = self._query_int(scope, "recent_days", 3, 1, 7)
                min_sample = self._query_int(scope, "min_sample", 5, 5, 100)
                limit = self._query_int(scope, "limit", 100, 1, 100)
                report = await asyncio.to_thread(
                    self.store.duration_anomaly_report, actor=user,
                    workspace_id=duration_anomalies.group(1),
                    baseline_days=baseline_days, recent_days=recent_days,
                    min_sample=min_sample, limit=limit,
                )
                return await self._respond(send, 200, {"duration_anomalies": report})
            if recommendation_lifecycle and method == "GET":
                window_days = self._query_int(scope, "window_days", 7, 1, 30)
                min_occurrences = self._query_int(scope, "min_occurrences", 2, 2, 20)
                min_sample = self._query_int(scope, "min_sample", 5, 3, 100)
                limit = self._query_int(scope, "limit", 50, 1, 100)
                report = await asyncio.to_thread(
                    self.store.recommendation_lifecycle_report, actor=user,
                    workspace_id=recommendation_lifecycle.group(1),
                    window_days=window_days, min_occurrences=min_occurrences,
                    min_sample=min_sample, limit=limit,
                )
                return await self._respond(send, 200, {"lifecycle": report})
            if remediation_effectiveness and method == "POST":
                payload = await self._body(receive)
                if set(payload) != {"schedule_id", "outcome_category", "evidence_reference"}:
                    return await self._respond(send, 400, {"error": "invalid_request"})
                key = self._header(scope, b"idempotency-key")
                if key is None:
                    return await self._respond(send, 400, {"error": "idempotency_key_required"})
                result = await asyncio.to_thread(
                    self.store.record_verified_remediation, actor=user,
                    workspace_id=remediation_effectiveness.group(1),
                    schedule_id=payload["schedule_id"],
                    outcome_category=payload["outcome_category"],
                    evidence_reference=payload["evidence_reference"],
                    idempotency_key=key,
                )
                return await self._respond(send, 201 if not result["replayed"] else 200,
                                           {"remediation": result})
            if remediation_effectiveness and method == "GET":
                min_sample = self._query_int(scope, "min_sample", 5, 3, 100)
                window_days = self._query_int(scope, "window_days", 7, 1, 30)
                limit = self._query_int(scope, "limit", 50, 1, 100)
                report = await asyncio.to_thread(
                    self.store.remediation_effectiveness_report, actor=user,
                    workspace_id=remediation_effectiveness.group(1),
                    min_sample=min_sample, window_days=window_days, limit=limit,
                )
                return await self._respond(send, 200, {"effectiveness": report})
            if recommendation_feedback and method == "POST":
                payload = await self._body(receive)
                if set(payload) != {"schedule_id", "outcome_category", "outcome"}:
                    return await self._respond(send, 400, {"error": "invalid_request"})
                key = self._header(scope, b"idempotency-key")
                if key is None:
                    return await self._respond(send, 400, {"error": "idempotency_key_required"})
                result = await asyncio.to_thread(
                    self.store.record_recommendation_feedback, actor=user,
                    workspace_id=recommendation_feedback.group(1),
                    schedule_id=payload["schedule_id"],
                    outcome_category=payload["outcome_category"],
                    outcome=payload["outcome"], idempotency_key=key,
                )
                return await self._respond(send, 201 if not result["replayed"] else 200,
                                           {"feedback": result})
            if recommendation_feedback and method == "GET":
                limit = self._query_int(scope, "limit", 100, 1, 100)
                report = await asyncio.to_thread(
                    self.store.recommendation_feedback_report, actor=user,
                    workspace_id=recommendation_feedback.group(1), limit=limit,
                )
                return await self._respond(send, 200, {"recommendation_feedback": report})
            if failure_patterns and method == "GET":
                window_days = self._query_int(scope, "window_days", 7, 1, 30)
                min_occurrences = self._query_int(scope, "min_occurrences", 2, 2, 20)
                limit = self._query_int(scope, "limit", 100, 1, 100)
                report = await asyncio.to_thread(
                    self.store.failure_pattern_report, actor=user,
                    workspace_id=failure_patterns.group(1),
                    window_days=window_days, min_occurrences=min_occurrences,
                    limit=limit,
                )
                return await self._respond(send, 200, {"failure_patterns": report})
            if stale and method == "GET":
                limit = self._query_int(scope, "limit", 50, 1, 200)
                rows = await asyncio.to_thread(
                    self.store.list_stale_occurrences, actor=user,
                    workspace_id=stale.group(1), limit=limit,
                )
                return await self._respond(send, 200, {"stale_occurrences": rows})
            if dashboard and method == "GET":
                result = await asyncio.to_thread(
                    self.store.dashboard, actor=user, workspace_id=dashboard.group(1),
                )
                return await self._respond(send, 200, {"dashboard": result})
            if base and method == "POST":
                payload = await self._body(receive)
                if set(payload) != {"task_type", "input_data", "interval_seconds", "first_run_at"}:
                    return await self._respond(send, 400, {"error": "invalid_request"})
                key = self._header(scope, b"idempotency-key")
                if key is None:
                    return await self._respond(send, 400, {"error": "idempotency_key_required"})
                result = await asyncio.to_thread(
                    self.store.create_schedule, actor=user, workspace_id=base.group(1),
                    task_type=payload["task_type"], input_data=payload["input_data"],
                    interval_seconds=payload["interval_seconds"],
                    first_run_at=payload["first_run_at"], idempotency_key=key,
                )
                return await self._respond(send, 201, {"schedule": self._public_schedule(result)})
            if base and method == "GET":
                limit = self._query_int(scope, "limit", 100, 1, 200)
                rows = await asyncio.to_thread(
                    self.store.list_schedules, actor=user, workspace_id=base.group(1), limit=limit,
                )
                return await self._respond(send, 200, {"schedules": rows})
            if item and method == "GET":
                result = await asyncio.to_thread(
                    self.store.get_schedule, actor=user,
                    workspace_id=item.group(1), schedule_id=item.group(2),
                )
                return await self._respond(
                    send, 200 if result is not None else 404,
                    {"schedule": self._public_schedule(result)} if result is not None else {"error": "not_found"},
                )
            if action and action.group(3) == "run-now" and method == "POST":
                payload = await self._body(receive)
                if payload:
                    return await self._respond(send, 400, {"error": "invalid_request"})
                key = self._header(scope, b"idempotency-key")
                if key is None:
                    return await self._respond(send, 400, {"error": "idempotency_key_required"})
                result = await asyncio.to_thread(
                    self.store.request_run_now, actor=user, workspace_id=action.group(1),
                    schedule_id=action.group(2), idempotency_key=key,
                )
                return await self._respond(send, 202, {"occurrence": result})
            if action and action.group(3) == "skip-next" and method == "POST":
                payload = await self._body(receive)
                if set(payload) != {"expected_version"} or type(payload["expected_version"]) is not int:
                    return await self._respond(send, 400, {"error": "invalid_request"})
                result = await asyncio.to_thread(
                    self.store.skip_next, actor=user, workspace_id=action.group(1),
                    schedule_id=action.group(2), expected_version=payload["expected_version"],
                )
                return await self._respond(send, 200, {"schedule": self._public_schedule(result)})
            if action and action.group(3) == "occurrences" and method == "GET":
                limit = self._query_int(scope, "limit", 50, 1, 200)
                rows = await asyncio.to_thread(
                    self.store.list_occurrences, actor=user, workspace_id=action.group(1),
                    schedule_id=action.group(2), limit=limit,
                )
                return await self._respond(send, 200, {"occurrences": rows})
            if audit and method == "GET":
                limit = self._query_int(scope, "limit", 100, 1, 500)
                rows = await asyncio.to_thread(
                    self.store.list_audit, actor=user, workspace_id=audit.group(1), limit=limit,
                )
                return await self._respond(send, 200, {"events": rows})
            if (item and method == "DELETE") or (action and action.group(3) in {"pause", "resume"} and method == "POST"):
                payload = await self._body(receive)
                if set(payload) != {"expected_version"} or type(payload["expected_version"]) is not int:
                    return await self._respond(send, 400, {"error": "invalid_request"})
                workspace_id = item.group(1) if item else action.group(1)
                schedule_id = item.group(2) if item else action.group(2)
                status = "deleted" if item else ("paused" if action.group(3) == "pause" else "active")
                result = await asyncio.to_thread(
                    self.store.set_status, actor=user, workspace_id=workspace_id,
                    schedule_id=schedule_id, status=status,
                    expected_version=payload["expected_version"],
                )
                return await self._respond(send, 200, {"schedule": self._public_schedule(result)})
            return await self._respond(send, 405, {"error": "method_not_allowed"})
        except PermissionError:
            return await self._respond(send, 403, {"error": "workspace_action_denied"})
        except RecurringJobConflict:
            return await self._respond(send, 409, {"error": "schedule_conflict"})
        except (ValueError, TypeError, UnicodeDecodeError, json.JSONDecodeError):
            return await self._respond(send, 400, {"error": "invalid_request"})
        except Exception:
            return await self._respond(send, 503, {"error": "recurring_automation_unavailable"})

    @staticmethod
    def _public_schedule(schedule):
        # The storage partition and creator identity are internal metadata.
        return {key: value for key, value in schedule.items()
                if key not in {"workspace_id", "created_by"}}

    async def _user(self, scope):
        token = self._header(scope, b"authorization")
        if token is None:
            return None
        scheme, sep, value = token.partition(" ")
        if not sep or scheme.lower() != "bearer" or not value or len(value) > 256:
            return None
        try:
            return await asyncio.to_thread(self.auth.resolve_session, value)
        except Exception:
            return None

    @staticmethod
    def _header(scope, name):
        for key, value in scope.get("headers", []):
            if isinstance(key, bytes) and key.lower() == name:
                try:
                    return value.decode("latin-1")
                except Exception:
                    return None
        return None

    @staticmethod
    def _query_int(scope, name, default, minimum, maximum):
        from urllib.parse import parse_qs
        values = parse_qs(scope.get("query_string", b"").decode("ascii"), strict_parsing=False).get(name)
        if not values:
            return default
        if len(values) != 1 or not values[0].isdigit():
            raise ValueError("invalid_query")
        result = int(values[0])
        if not minimum <= result <= maximum:
            raise ValueError("invalid_query")
        return result

    @staticmethod
    async def _body(receive):
        chunks = bytearray()
        while True:
            event = await receive()
            if event.get("type") == "http.disconnect":
                raise ValueError("client disconnected")
            if event.get("type") != "http.request":
                continue
            chunks.extend(event.get("body", b""))
            if len(chunks) > 16_384:
                raise ValueError("request too large")
            if not event.get("more_body", False):
                break
        value = json.loads(chunks.decode("utf-8") or "{}")
        if not isinstance(value, dict):
            raise ValueError("JSON object required")
        return value

    @staticmethod
    async def _respond(send, status, payload):
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        await send({"type": "http.response.start", "status": status, "headers": [
            (b"content-type", b"application/json; charset=utf-8"),
            (b"content-length", str(len(body)).encode("ascii")),
            (b"cache-control", b"no-store"),
            (b"x-content-type-options", b"nosniff"),
        ]})
        await send({"type": "http.response.body", "body": body})
