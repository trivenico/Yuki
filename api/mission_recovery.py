"""Authenticated API for mission recovery diagnoses and plans."""
from __future__ import annotations

import asyncio
import json
import re
from typing import Any

from automation.mission_recovery_intelligence import (
    MissionRecoveryDiagnosisConflict, MissionRecoveryIntelligence,
)
from automation.mission_recovery_planning import (
    MissionRecoveryPlanConflict, MissionRecoveryPlanningEngine,
)
from core.auth import BuiltInAuthService

_MISSION = r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}"
_RECORD = r"[0-9a-f]{32}"
_KEY = re.compile(r"^[A-Za-z0-9._:-]{8,128}$")


class AuthenticatedMissionRecoveryAPI:
    """Expose diagnosis and plan persistence without exposing execution controls."""

    def __init__(
        self, app: Any, auth_service: BuiltInAuthService,
        diagnoses: MissionRecoveryIntelligence, planning: MissionRecoveryPlanningEngine,
    ):
        if not isinstance(auth_service, BuiltInAuthService):
            raise TypeError("auth_service must be a BuiltInAuthService")
        if not isinstance(diagnoses, MissionRecoveryIntelligence):
            raise TypeError("diagnoses must be MissionRecoveryIntelligence")
        if not isinstance(planning, MissionRecoveryPlanningEngine):
            raise TypeError("planning must be MissionRecoveryPlanningEngine")
        if planning.diagnoses is not diagnoses or planning.missions is not diagnoses.missions:
            raise ValueError("planning and diagnosis services must share exact mission dependencies")
        self.app, self.auth, self.diagnoses, self.planning = app, auth_service, diagnoses, planning

    def __getattr__(self, name):
        return getattr(self.app, name)

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "/")
        create_diagnosis = re.fullmatch(rf"/v1/missions/({_MISSION})/recovery-diagnoses", path)
        get_diagnosis = re.fullmatch(rf"/v1/missions/({_MISSION})/recovery-diagnoses/({_RECORD})", path)
        create_plan = re.fullmatch(rf"/v1/missions/({_MISSION})/recovery-plans", path)
        get_plan = re.fullmatch(rf"/v1/missions/({_MISSION})/recovery-plans/({_RECORD})", path)
        if not any((create_diagnosis, get_diagnosis, create_plan, get_plan)):
            await self.app(scope, receive, send)
            return
        user = await self._user(scope)
        if user is None:
            return await self._respond(send, 401, {"error": "authentication_required"})
        method = scope.get("method", "GET").upper()
        try:
            if create_diagnosis and method == "POST":
                payload = await self._body(receive)
                if set(payload) - {"snapshot_id"}:
                    return await self._respond(send, 400, {"error": "invalid_request"})
                snapshot_id = payload.get("snapshot_id")
                if snapshot_id is not None and (
                    not isinstance(snapshot_id, str) or not re.fullmatch(_RECORD, snapshot_id)
                ):
                    return await self._respond(send, 400, {"error": "invalid_request"})
                key = self._header(scope, b"idempotency-key")
                if key is None or not _KEY.fullmatch(key):
                    return await self._respond(send, 400, {"error": "idempotency_key_required"})
                result = await asyncio.to_thread(
                    self.diagnoses.diagnose, actor_id=user.user_id,
                    mission_id=create_diagnosis.group(1), snapshot_id=snapshot_id,
                    idempotency_key=key,
                )
                return await self._respond(send, 200 if result["replayed"] else 201, result)
            if get_diagnosis and method == "GET":
                result = await asyncio.to_thread(
                    self.diagnoses.get, actor_id=user.user_id,
                    diagnosis_id=get_diagnosis.group(2),
                )
                if result["diagnosis"]["mission_id"] != get_diagnosis.group(1):
                    return await self._respond(send, 404, {"error": "not_found"})
                return await self._respond(send, 200, result)
            if create_plan and method == "POST":
                payload = await self._body(receive)
                if set(payload) != {"diagnosis_id"} or not isinstance(payload.get("diagnosis_id"), str):
                    return await self._respond(send, 400, {"error": "invalid_request"})
                key = self._header(scope, b"idempotency-key")
                if key is None or not _KEY.fullmatch(key):
                    return await self._respond(send, 400, {"error": "idempotency_key_required"})
                result = await asyncio.to_thread(
                    self.planning.create, actor_id=user.user_id,
                    diagnosis_id=payload["diagnosis_id"], idempotency_key=key,
                )
                if result["plan"]["mission_id"] != create_plan.group(1):
                    return await self._respond(send, 404, {"error": "not_found"})
                return await self._respond(send, 200 if result["replayed"] else 201, result)
            if get_plan and method == "GET":
                result = await asyncio.to_thread(
                    self.planning.get, actor_id=user.user_id, plan_id=get_plan.group(2),
                )
                if result["plan"]["mission_id"] != get_plan.group(1):
                    return await self._respond(send, 404, {"error": "not_found"})
                return await self._respond(send, 200, result)
            return await self._respond(send, 405, {"error": "method_not_allowed"})
        except PermissionError:
            return await self._respond(send, 403, {"error": "mission_action_denied"})
        except KeyError:
            return await self._respond(send, 404, {"error": "not_found"})
        except (MissionRecoveryDiagnosisConflict, MissionRecoveryPlanConflict):
            return await self._respond(send, 409, {"error": "recovery_state_conflict"})
        except (ValueError, TypeError, UnicodeDecodeError):
            return await self._respond(send, 400, {"error": "invalid_request"})
        except Exception:
            return await self._respond(send, 503, {"error": "mission_recovery_unavailable"})

    async def _user(self, scope):
        values = [
            value for key, value in scope.get("headers", [])
            if isinstance(key, bytes) and key.lower() == b"authorization"
            and isinstance(value, bytes)
        ]
        if len(values) != 1:
            return None
        scheme, separator, token = values[0].decode("latin-1").partition(" ")
        if not separator or scheme.lower() != "bearer" or not 20 <= len(token) <= 256:
            return None
        try:
            return await asyncio.to_thread(self.auth.resolve_session, token)
        except Exception:
            return None

    @staticmethod
    def _header(scope, name):
        values = [
            value.decode("latin-1") for key, value in scope.get("headers", [])
            if isinstance(key, bytes) and key.lower() == name and isinstance(value, bytes)
        ]
        return values[0] if len(values) == 1 else None

    @staticmethod
    async def _body(receive):
        chunks = bytearray()
        while True:
            message = await receive()
            if message.get("type") == "http.disconnect":
                raise ValueError("client disconnected")
            if message.get("type") != "http.request":
                continue
            chunks.extend(message.get("body", b""))
            if len(chunks) > 4096:
                raise ValueError("request too large")
            if not message.get("more_body", False):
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
