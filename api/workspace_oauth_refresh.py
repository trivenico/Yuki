"""Authenticated operator controls for quarantined workspace OAuth refreshes."""
from __future__ import annotations

import asyncio
import json
import re
from typing import Any

from core.auth import BuiltInAuthService
from automation.workspace_oauth_refresh_ledger import WorkspaceOAuthRefreshLedger
from automation.provider_rate_limit_ledger import ProviderRateLimitLedger
from automation.workspace_oauth_refresh_alerts import WorkspaceOAuthRefreshAlertService
from automation.workspace_oauth_notification_outbox import WorkspaceOAuthNotificationOutbox

_WORKSPACE = r"ws-[A-Za-z0-9_-]{20,80}"
_PROVIDER = r"[A-Za-z0-9][A-Za-z0-9_.:@+-]{0,255}"


class AuthenticatedWorkspaceOAuthRefreshAPI:
    """Expose narrowly scoped recovery controls; credentials remain host-owned."""

    def __init__(self, app: Any, auth_service: BuiltInAuthService,
                 ledger: WorkspaceOAuthRefreshLedger,
                 rate_limiter: ProviderRateLimitLedger | None = None,
                 alert_service: WorkspaceOAuthRefreshAlertService | None = None,
                 notification_outbox: WorkspaceOAuthNotificationOutbox | None = None):
        if not isinstance(auth_service, BuiltInAuthService):
            raise TypeError("auth_service must be a BuiltInAuthService")
        if not isinstance(ledger, WorkspaceOAuthRefreshLedger):
            raise TypeError("refresh ledger is required")
        if rate_limiter is not None and not isinstance(rate_limiter, ProviderRateLimitLedger):
            raise TypeError("rate_limiter must be a ProviderRateLimitLedger")
        if alert_service is not None and not isinstance(alert_service, WorkspaceOAuthRefreshAlertService):
            raise TypeError('alert_service must be a WorkspaceOAuthRefreshAlertService')
        if notification_outbox is not None and not isinstance(
            notification_outbox, WorkspaceOAuthNotificationOutbox
        ):
            raise TypeError("notification_outbox must be a WorkspaceOAuthNotificationOutbox")
        if notification_outbox is not None and notification_outbox._path != ledger.database_path:
            raise ValueError("notification outbox must share the refresh ledger database")
        self.app, self.auth, self.ledger = app, auth_service, ledger
        self.rate_limiter = rate_limiter
        self.alert_service = alert_service
        self.notification_outbox = notification_outbox

    def __getattr__(self, name):
        return getattr(self.app, name)

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "/")
        stale = re.fullmatch(
            rf"/v1/workspaces/({_WORKSPACE})/integrations/oauth/refresh-cycles/([0-9a-f]{{32}})/resolve",
            path,
        )
        schedule = re.fullmatch(
            rf"/v1/workspaces/({_WORKSPACE})/integrations/oauth/refresh-schedules/({_PROVIDER})/({_PROVIDER})",
            path,
        )
        reauth = re.fullmatch(
            rf"/v1/workspaces/({_WORKSPACE})/integrations/oauth/refresh-schedules/({_PROVIDER})/({_PROVIDER})/reauthorize",
            path,
        )
        dashboard = re.fullmatch(
            rf"/v1/workspaces/({_WORKSPACE})/integrations/oauth/refresh-dashboard", path,
        )
        audit = re.fullmatch(
            rf"/v1/workspaces/({_WORKSPACE})/integrations/oauth/refresh-audit", path,
        )
        alerts = re.fullmatch(
            rf"/v1/workspaces/({_WORKSPACE})/integrations/oauth/refresh-alerts", path,
        )
        evaluate_alerts = re.fullmatch(
            rf"/v1/workspaces/({_WORKSPACE})/integrations/oauth/refresh-alerts/evaluate", path,
        )
        alert_events = re.fullmatch(
            rf"/v1/workspaces/({_WORKSPACE})/integrations/oauth/refresh-alert-events", path,
        )
        notification_dispatch = re.fullmatch(
            rf"/v1/workspaces/({_WORKSPACE})/integrations/oauth/refresh-notifications/dispatch", path,
        )
        notification_status = re.fullmatch(
            rf"/v1/workspaces/({_WORKSPACE})/integrations/oauth/refresh-notifications", path,
        )
        if stale is None and reauth is None and schedule is None and dashboard is None and audit is None and alerts is None and evaluate_alerts is None and alert_events is None and notification_dispatch is None and notification_status is None:
            await self.app(scope, receive, send)
            return
        try:
            token = self._token(scope)
            if token is None:
                return await self._respond(send, 401, {"error": "authentication_required"})
            actor = await asyncio.to_thread(self.auth.resolve_session, token)
            if actor is None:
                return await self._respond(send, 401, {"error": "authentication_required"})
            method = scope.get("method", "").upper()
            if dashboard is not None and method == "GET":
                workspace_id = dashboard.group(1)
                result = await asyncio.to_thread(
                    self.ledger.dashboard, actor=actor, workspace_id=workspace_id,
                )
                # Quota buckets are provider-wide across tenants. Expose their
                # global capacity/consumption only to workspace managers, never
                # to ordinary members who can read their own schedules.
                show_global_quota = False
                if self.rate_limiter is not None:
                    try:
                        await asyncio.to_thread(
                            self.ledger._allowed, actor, workspace_id, "integrations:manage",
                        )
                        show_global_quota = True
                    except PermissionError:
                        pass
                if show_global_quota:
                    providers = sorted({row["provider_id"] for row in result["schedules"]})
                    quotas = {}
                    for provider_id in providers:
                        try:
                            quotas[provider_id] = await asyncio.to_thread(
                                self.rate_limiter.snapshot, provider_id,
                            )
                        except ValueError:
                            quotas[provider_id] = {"configured": False}
                    result["provider_quotas"] = quotas
                else:
                    result["provider_quotas"] = {}
                return await self._respond(send, 200, result)
            if audit is not None and method == "GET":
                workspace_id = audit.group(1)
                events = await asyncio.to_thread(
                    self.ledger.audit_events, actor=actor, workspace_id=workspace_id,
                )
                return await self._respond(send, 200, {"events": events})
            if alerts is not None and method == "GET":
                if self.alert_service is None:
                    return await self._respond(send, 503, {"error": "alerting_unavailable"})
                events = await asyncio.to_thread(
                    self.alert_service.list_alerts, actor=actor, workspace_id=alerts.group(1),
                )
                return await self._respond(send, 200, {"alerts": events})
            if alert_events is not None and method == "GET":
                if self.alert_service is None:
                    return await self._respond(send, 503, {"error": "alerting_unavailable"})
                events = await asyncio.to_thread(
                    self.alert_service.list_events, actor=actor, workspace_id=alert_events.group(1),
                )
                return await self._respond(send, 200, {"events": events})
            if evaluate_alerts is not None and method == "POST":
                if self.alert_service is None:
                    return await self._respond(send, 503, {"error": "alerting_unavailable"})
                payload = await self._body(receive)
                if payload:
                    return await self._respond(send, 400, {"error": "invalid_request"})
                result = await asyncio.to_thread(
                    self.alert_service.evaluate, actor=actor,
                    workspace_id=evaluate_alerts.group(1),
                )
                return await self._respond(send, 200, result)
            if notification_status is not None and method == "GET":
                if self.notification_outbox is None:
                    return await self._respond(send, 503, {"error": "notification_delivery_unavailable"})
                rows = await asyncio.to_thread(
                    self.notification_outbox.list_deliveries, actor=actor,
                    workspace_id=notification_status.group(1),
                )
                return await self._respond(send, 200, {"deliveries": rows})
            if notification_dispatch is not None and method == "POST":
                if self.notification_outbox is None:
                    return await self._respond(send, 503, {"error": "notification_delivery_unavailable"})
                payload = await self._body(receive)
                if payload:
                    return await self._respond(send, 400, {"error": "invalid_request"})
                result = await asyncio.to_thread(
                    self.notification_outbox.dispatch_due, actor=actor,
                    workspace_id=notification_dispatch.group(1),
                )
                return await self._respond(send, 200, result)
            if schedule is not None and method == "GET":
                workspace_id, provider_id, account_id = schedule.groups()
                result = await asyncio.to_thread(
                    self.ledger.get_schedule, actor=actor, workspace_id=workspace_id,
                    provider_id=provider_id, account_id=account_id,
                )
                if result is None:
                    return await self._respond(send, 404, {"error": "schedule_not_found"})
                return await self._respond(send, 200, {"schedule": result})
            if method != "POST":
                return await self._respond(send, 405, {"error": "method_not_allowed"})
            payload = await self._body(receive)
            if stale is not None:
                workspace_id, cycle_id = stale.groups()
                if payload:
                    return await self._respond(send, 400, {"error": "invalid_request"})
                await asyncio.to_thread(
                    self.ledger.resolve_stale, actor=actor,
                    workspace_id=workspace_id, cycle_id=cycle_id,
                )
                return await self._respond(send, 200, {
                    "resolved": True, "automatic_retry": False,
                    "reauthorization_required": True,
                })
            workspace_id, provider_id, account_id = reauth.groups()
            if set(payload) != {"expected_updated_at", "next_run_at"}:
                return await self._respond(send, 400, {"error": "invalid_request"})
            if (type(payload["expected_updated_at"]) is not int
                    or type(payload["next_run_at"]) is not int):
                return await self._respond(send, 400, {"error": "invalid_request"})
            await asyncio.to_thread(
                self.ledger.reschedule_after_reauthorization,
                actor=actor, workspace_id=workspace_id, provider_id=provider_id,
                account_id=account_id,
                expected_updated_at=payload["expected_updated_at"],
                next_run_at=payload["next_run_at"],
            )
            return await self._respond(send, 200, {
                "rescheduled": True, "fresh_authorization_confirmed": True,
            })
        except PermissionError:
            return await self._respond(send, 403, {"error": "workspace_action_denied"})
        except ValueError:
            return await self._respond(send, 400, {"error": "invalid_request"})
        except Exception:
            return await self._respond(send, 409, {"error": "refresh_recovery_conflict"})

    @staticmethod
    def _token(scope):
        values = [v for k, v in scope.get("headers", [])
                  if isinstance(k, bytes) and k.lower() == b"authorization" and isinstance(v, bytes)]
        if len(values) != 1:
            return None
        scheme, sep, token = values[0].decode("latin-1").partition(" ")
        return token if sep and scheme.lower() == "bearer" and 20 <= len(token) <= 256 else None

    @staticmethod
    async def _body(receive):
        chunks = bytearray()
        while True:
            message = await receive()
            if message.get("type") != "http.request":
                raise ValueError("invalid_body")
            chunks.extend(message.get("body", b""))
            if len(chunks) > 4096:
                raise ValueError("body_too_large")
            if not message.get("more_body", False):
                break
        value = json.loads(chunks.decode("utf-8")) if chunks else {}
        if not isinstance(value, dict):
            raise ValueError("invalid_body")
        return value

    @staticmethod
    async def _respond(send, status, payload):
        body = json.dumps(payload, separators=(",", ":")).encode()
        await send({"type": "http.response.start", "status": status, "headers": [
            (b"content-type", b"application/json; charset=utf-8"),
            (b"content-length", str(len(body)).encode()),
            (b"cache-control", b"no-store"),
            (b"x-content-type-options", b"nosniff"),
        ]})
        await send({"type": "http.response.body", "body": body})
