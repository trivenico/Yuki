"""Authenticated owner-scoped mission cycle lifecycle API.

This API creates, reads, and marks stale cycle records interrupted. It never
invokes MissionCycleRunner or dispatches executable tasks.
"""
from __future__ import annotations

import asyncio
import json
import re
from urllib.parse import parse_qs
from typing import Any, Callable

from automation.mission_cycle_ledger import MissionCycleConflict, MissionCycleLedger
from automation.mission_cycle_notification_outbox import MissionCycleNotificationOutbox
from core.auth import BuiltInAuthService

_MISSION = r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}"
_CYCLE = r"[0-9a-f]{32}"
_KEY = re.compile(r"^[A-Za-z0-9._:-]{8,100}$")


class AuthenticatedMissionCycleAPI:
    def __init__(
        self, app: Any, auth_service: BuiltInAuthService,
        ledger: MissionCycleLedger,
        resolve_owner: Callable[[Any, str], str],
        notification_outbox: MissionCycleNotificationOutbox | None = None,
    ) -> None:
        if not isinstance(auth_service, BuiltInAuthService):
            raise TypeError("auth_service must be a BuiltInAuthService")
        if not isinstance(ledger, MissionCycleLedger):
            raise TypeError("ledger must be a MissionCycleLedger")
        if not callable(resolve_owner):
            raise TypeError("a trusted authenticated-user-to-owner resolver is required")
        if notification_outbox is not None and not isinstance(notification_outbox, MissionCycleNotificationOutbox):
            raise TypeError("notification_outbox must be a MissionCycleNotificationOutbox")
        if notification_outbox is not None and notification_outbox._path != ledger.database_path:
            raise ValueError("notification outbox must share the mission cycle database")
        self.app, self.auth, self.ledger, self._resolve_owner = app, auth_service, ledger, resolve_owner
        self.notification_outbox = notification_outbox

    def __getattr__(self, name):
        return getattr(self.app, name)

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "/")
        create = re.fullmatch(rf"/v1/missions/({_MISSION})/cycles", path)
        summary = re.fullmatch(rf"/v1/missions/({_MISSION})/cycles/summary", path)
        recover = re.fullmatch(rf"/v1/missions/({_MISSION})/cycles/recover", path)
        read = re.fullmatch(rf"/v1/missions/({_MISSION})/cycles/({_CYCLE})", path)
        events = re.fullmatch(rf"/v1/missions/({_MISSION})/cycles/({_CYCLE})/events", path)
        alerts = re.fullmatch(rf"/v1/missions/({_MISSION})/cycles/alerts", path)
        alert_evaluate = re.fullmatch(rf"/v1/missions/({_MISSION})/cycles/alerts/evaluate", path)
        alert_ack = re.fullmatch(rf"/v1/missions/({_MISSION})/cycles/alerts/([0-9a-f]{32})/ack", path)
        alert_events = re.fullmatch(rf"/v1/missions/({_MISSION})/cycles/alert-events", path)
        notification_enqueue = re.fullmatch(rf"/v1/missions/({_MISSION})/cycles/alerts/notifications/enqueue", path)
        notification_list = re.fullmatch(rf"/v1/missions/({_MISSION})/cycles/alerts/notifications", path)
        notification_dispatch = re.fullmatch(rf"/v1/missions/({_MISSION})/cycles/alerts/notifications/dispatch", path)
        if not any((create, summary, recover, read, events, alerts, alert_evaluate, alert_ack, alert_events, notification_enqueue, notification_list, notification_dispatch)):
            await self.app(scope, receive, send)
            return
        user = await self._user(scope)
        if user is None:
            return await self._respond(send, 401, {"error": "authentication_required"})
        mission_id = (create or summary or recover or read or events or alerts or alert_evaluate or alert_ack or alert_events or notification_enqueue or notification_list or notification_dispatch).group(1)
        try:
            owner_id = await asyncio.to_thread(self._resolve_owner, user, mission_id)
            if not isinstance(owner_id, str) or not owner_id.strip():
                raise PermissionError("owner resolution denied")
            method = scope.get("method", "GET").upper()
            if create and method == "GET":
                query = parse_qs(scope.get("query_string", b"").decode("ascii"), strict_parsing=True)
                allowed = {"limit", "before_started_at", "before_cycle_id"}
                if set(query) - allowed or any(len(values) != 1 for values in query.values()):
                    return await self._respond(send, 400, {"error": "invalid_request"})
                limit = int(query.get("limit", ["25"])[0])
                result = await asyncio.to_thread(
                    self.ledger.list_cycles, owner_id=owner_id, mission_id=mission_id,
                    limit=limit, before_started_at=query.get("before_started_at", [None])[0],
                    before_cycle_id=query.get("before_cycle_id", [None])[0],
                )
                return await self._respond(send, 200, result)
            if alert_evaluate and method == "POST":
                payload = await self._body(receive)
                allowed = {"stale_after_seconds", "failure_threshold", "prolonged_after_seconds"}
                if set(payload) - allowed:
                    return await self._respond(send, 400, {"error": "invalid_request"})
                if self.notification_outbox is not None:
                    await asyncio.to_thread(
                        self.notification_outbox.prepare_mission,
                        owner_id=owner_id, mission_id=mission_id,
                    )
                result = await asyncio.to_thread(self.ledger.evaluate_alerts, owner_id=owner_id, mission_id=mission_id, **payload)
                return await self._respond(send, 200, result)
            if alerts and method == "GET":
                query = parse_qs(scope.get("query_string", b"").decode("ascii"), strict_parsing=True)
                if set(query) - {"limit"} or any(len(v) != 1 for v in query.values()):
                    return await self._respond(send, 400, {"error": "invalid_request"})
                result = await asyncio.to_thread(self.ledger.list_alerts, owner_id=owner_id, mission_id=mission_id, limit=int(query.get("limit", ["50"])[0]))
                return await self._respond(send, 200, {"alerts": list(result)})
            if alert_ack and method == "POST":
                payload = await self._body(receive)
                if payload:
                    return await self._respond(send, 400, {"error": "invalid_request"})
                if self.notification_outbox is not None:
                    await asyncio.to_thread(
                        self.notification_outbox.prepare_mission,
                        owner_id=owner_id, mission_id=mission_id,
                    )
                result = await asyncio.to_thread(self.ledger.acknowledge_alert, owner_id=owner_id, mission_id=mission_id, alert_id=alert_ack.group(2))
                return await self._respond(send, 200, {"alert": result})
            if notification_enqueue and method == "POST":
                if self.notification_outbox is None:
                    return await self._respond(send, 503, {"error": "notification_delivery_unconfigured"})
                payload = await self._body(receive)
                if set(payload) != {"event_ids"} or not isinstance(payload["event_ids"], list):
                    return await self._respond(send, 400, {"error": "invalid_request"})
                result = await asyncio.to_thread(
                    self.notification_outbox.enqueue_alert_events,
                    owner_id=owner_id, mission_id=mission_id, event_ids=payload["event_ids"],
                )
                return await self._respond(send, 202, result)
            if notification_list and method == "GET":
                if self.notification_outbox is None:
                    return await self._respond(send, 503, {"error": "notification_delivery_unconfigured"})
                query = parse_qs(scope.get("query_string", b"").decode("ascii"), strict_parsing=True)
                if set(query) - {"limit"} or any(len(v) != 1 for v in query.values()):
                    return await self._respond(send, 400, {"error": "invalid_request"})
                rows = await asyncio.to_thread(
                    self.notification_outbox.list_deliveries, owner_id=owner_id,
                    mission_id=mission_id, limit=int(query.get("limit", ["100"])[0]),
                )
                return await self._respond(send, 200, {"deliveries": list(rows)})
            if notification_dispatch and method == "POST":
                if self.notification_outbox is None:
                    return await self._respond(send, 503, {"error": "notification_delivery_unconfigured"})
                payload = await self._body(receive)
                if set(payload) - {"limit"} or ("limit" in payload and type(payload["limit"]) is not int):
                    return await self._respond(send, 400, {"error": "invalid_request"})
                result = await asyncio.to_thread(
                    self.notification_outbox.dispatch_due, owner_id=owner_id,
                    mission_id=mission_id, limit=payload.get("limit", 20),
                )
                return await self._respond(send, 200, result)
            if alert_events and method == "GET":
                query = parse_qs(scope.get("query_string", b"").decode("ascii"), strict_parsing=True)
                if set(query) - {"limit", "before_event_id"} or any(len(v) != 1 for v in query.values()):
                    return await self._respond(send, 400, {"error": "invalid_request"})
                cursor = query.get("before_event_id", [None])[0]
                result = await asyncio.to_thread(self.ledger.list_alert_events, owner_id=owner_id, mission_id=mission_id, limit=int(query.get("limit", ["100"])[0]), before_event_id=(int(cursor) if cursor is not None else None))
                return await self._respond(send, 200, result)

            if events and method == "GET":
                query = parse_qs(scope.get("query_string", b"").decode("ascii"), strict_parsing=True)
                if set(query) - {"limit", "before_event_id"} or any(len(v) != 1 for v in query.values()):
                    return await self._respond(send, 400, {"error": "invalid_request"})
                limit = int(query.get("limit", ["50"])[0])
                cursor = query.get("before_event_id", [None])[0]
                result = await asyncio.to_thread(
                    self.ledger.list_events, owner_id=owner_id, mission_id=mission_id,
                    cycle_id=events.group(2), limit=limit,
                    before_event_id=(int(cursor) if cursor is not None else None),
                )
                return await self._respond(send, 200, result)

            if summary and method == "GET":
                if scope.get("query_string", b""):
                    return await self._respond(send, 400, {"error": "invalid_request"})
                result = await asyncio.to_thread(self.ledger.summary, owner_id=owner_id, mission_id=mission_id)
                return await self._respond(send, 200, {"summary": result})

            if create and method == "POST":
                payload = await self._body(receive)
                if set(payload) != {"max_tasks"} or type(payload["max_tasks"]) is not int:
                    return await self._respond(send, 400, {"error": "invalid_request"})
                key = self._header(scope, b"idempotency-key")
                if key is None or not _KEY.fullmatch(key):
                    return await self._respond(send, 400, {"error": "idempotency_key_required"})
                result = await asyncio.to_thread(
                    self.ledger.start, owner_id=owner_id, mission_id=mission_id,
                    idempotency_key=key, max_tasks=payload["max_tasks"],
                )
                return await self._respond(send, 201, {"cycle": result})
            if read and method == "GET":
                result = await asyncio.to_thread(
                    self.ledger.get, owner_id=owner_id, mission_id=mission_id,
                    cycle_id=read.group(2),
                )
                return await self._respond(send, 200, {"cycle": result})
            if recover and method == "POST":
                payload = await self._body(receive)
                if set(payload) != {"heartbeat_before", "max_rows"}:
                    return await self._respond(send, 400, {"error": "invalid_request"})
                if (not isinstance(payload["heartbeat_before"], str)
                    or type(payload["max_rows"]) is not int):
                    return await self._respond(send, 400, {"error": "invalid_request"})
                result = await asyncio.to_thread(
                    self.ledger.interrupt_stale, owner_id=owner_id,
                    mission_id=mission_id, heartbeat_before=payload["heartbeat_before"],
                    max_rows=payload["max_rows"],
                )
                return await self._respond(send, 200, {"interrupted": list(result), "resumed": 0})
            return await self._respond(send, 405, {"error": "method_not_allowed"})
        except PermissionError:
            return await self._respond(send, 403, {"error": "mission_action_denied"})
        except KeyError:
            return await self._respond(send, 404, {"error": "not_found"})
        except MissionCycleConflict:
            return await self._respond(send, 409, {"error": "cycle_state_conflict"})
        except (ValueError, TypeError, UnicodeDecodeError):
            return await self._respond(send, 400, {"error": "invalid_request"})
        except Exception:
            return await self._respond(send, 503, {"error": "mission_cycle_unavailable"})

    async def _user(self, scope):
        headers = [
            value for key, value in scope.get("headers", [])
            if isinstance(key, bytes) and key.lower() == b"authorization"
            and isinstance(value, bytes)
        ]
        if len(headers) != 1:
            return None
        scheme, separator, token = headers[0].decode("latin-1").partition(" ")
        if not separator or scheme.lower() != "bearer" or not 20 <= len(token) <= 256:
            return None
        try:
            return await asyncio.to_thread(self.auth.resolve_session, token)
        except Exception:
            return None

    @staticmethod
    def _header(scope, name):
        values = [value.decode("latin-1") for key, value in scope.get("headers", [])
                  if isinstance(key, bytes) and key.lower() == name and isinstance(value, bytes)]
        return values[0] if len(values) == 1 else None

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
            if len(chunks) > 4096:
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
