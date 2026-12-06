"""Authenticated API for mission recovery diagnoses and plans."""
from __future__ import annotations

import asyncio
import json
import re
from urllib.parse import parse_qs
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


class AuthenticatedMissionRecoveryOutcomeAPI:
    """Expose immutable before/after recovery observations for authenticated owners."""

    def __init__(self, app: Any, auth_service: BuiltInAuthService, outcomes: Any):
        from automation.mission_recovery_outcomes import MissionRecoveryOutcomeStore
        if not isinstance(auth_service, BuiltInAuthService):
            raise TypeError("auth_service must be a BuiltInAuthService")
        if not isinstance(outcomes, MissionRecoveryOutcomeStore):
            raise TypeError("outcomes must be a MissionRecoveryOutcomeStore")
        self.app, self.auth, self.outcomes = app, auth_service, outcomes

    def __getattr__(self, name):
        return getattr(self.app, name)

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "/")
        create = re.fullmatch(rf"/v1/missions/({_MISSION})/recovery-outcomes", path)
        read = re.fullmatch(rf"/v1/missions/({_MISSION})/recovery-outcomes/({_RECORD})", path)
        learning = re.fullmatch(rf"/v1/missions/({_MISSION})/recovery-learning", path)
        specialist_activity = re.fullmatch(rf"/v1/missions/({_MISSION})/specialist-activity", path)
        specialist_execution = re.fullmatch(rf"/v1/missions/({_MISSION})/specialist-execution", path)
        specialist_capabilities = re.fullmatch(rf"/v1/missions/({_MISSION})/specialist-capability-coverage", path)
        if not create and not read and not learning and not specialist_activity and not specialist_execution and not specialist_capabilities:
            await self.app(scope, receive, send)
            return
        user = await AuthenticatedMissionRecoveryAPI._user(self, scope)
        if user is None:
            return await AuthenticatedMissionRecoveryAPI._respond(send, 401, {"error": "authentication_required"})
        method = scope.get("method", "GET").upper()
        try:
            if create and method == "POST":
                payload = await AuthenticatedMissionRecoveryAPI._body(receive)
                if set(payload) - {"before_snapshot_id", "after_snapshot_id", "plan_id"}:
                    return await AuthenticatedMissionRecoveryAPI._respond(send, 400, {"error": "invalid_request"})
                if not {"before_snapshot_id", "after_snapshot_id"} <= set(payload):
                    return await AuthenticatedMissionRecoveryAPI._respond(send, 400, {"error": "invalid_request"})
                if any(not isinstance(payload.get(key), str) or not re.fullmatch(_RECORD, payload[key])
                       for key in ("before_snapshot_id", "after_snapshot_id")):
                    return await AuthenticatedMissionRecoveryAPI._respond(send, 400, {"error": "invalid_request"})
                if "plan_id" in payload and (
                    not isinstance(payload["plan_id"], str) or not re.fullmatch(_RECORD, payload["plan_id"])
                ):
                    return await AuthenticatedMissionRecoveryAPI._respond(send, 400, {"error": "invalid_request"})
                key = AuthenticatedMissionRecoveryAPI._header(scope, b"idempotency-key")
                if key is None or not _KEY.fullmatch(key):
                    return await AuthenticatedMissionRecoveryAPI._respond(send, 400, {"error": "idempotency_key_required"})
                result = await asyncio.to_thread(
                    self.outcomes.record, actor_id=user.user_id,
                    before_snapshot_id=payload["before_snapshot_id"],
                    after_snapshot_id=payload["after_snapshot_id"],
                    plan_id=payload.get("plan_id"), idempotency_key=key,
                )
                if result["outcome"]["mission_id"] != create.group(1):
                    return await AuthenticatedMissionRecoveryAPI._respond(send, 404, {"error": "not_found"})
                return await AuthenticatedMissionRecoveryAPI._respond(
                    send, 200 if result["replayed"] else 201, result,
                )
            if read and method == "GET":
                result = await asyncio.to_thread(
                    self.outcomes.get, actor_id=user.user_id, outcome_id=read.group(2),
                )
                if result["outcome"]["mission_id"] != read.group(1):
                    return await AuthenticatedMissionRecoveryAPI._respond(send, 404, {"error": "not_found"})
                return await AuthenticatedMissionRecoveryAPI._respond(send, 200, result)
            if learning and method == "GET":
                raw_query = scope.get("query_string", b"")
                query = parse_qs(raw_query.decode("ascii"), strict_parsing=True) if raw_query else {}
                if set(query) - {"min_sample"} or any(len(values) != 1 for values in query.values()):
                    return await AuthenticatedMissionRecoveryAPI._respond(send, 400, {"error": "invalid_request"})
                min_sample = 3
                if "min_sample" in query:
                    value = query["min_sample"][0]
                    if not value.isascii() or not value.isdigit():
                        return await AuthenticatedMissionRecoveryAPI._respond(send, 400, {"error": "invalid_request"})
                    min_sample = int(value)
                result = await asyncio.to_thread(
                    self.outcomes.learning_report, actor_id=user.user_id,
                    mission_id=learning.group(1), min_sample=min_sample,
                )
                return await AuthenticatedMissionRecoveryAPI._respond(send, 200, result)
            if specialist_activity and method == "GET":
                raw_query = scope.get("query_string", b"")
                query = parse_qs(raw_query.decode("ascii"), strict_parsing=True) if raw_query else {}
                if set(query) - {"min_sample"} or any(len(values) != 1 for values in query.values()):
                    return await AuthenticatedMissionRecoveryAPI._respond(send, 400, {"error": "invalid_request"})
                min_sample = 3
                if "min_sample" in query:
                    value = query["min_sample"][0]
                    if not value.isascii() or not value.isdigit():
                        return await AuthenticatedMissionRecoveryAPI._respond(send, 400, {"error": "invalid_request"})
                    min_sample = int(value)
                result = await asyncio.to_thread(
                    self.outcomes.specialist_activity_report, actor_id=user.user_id,
                    mission_id=specialist_activity.group(1), min_sample=min_sample,
                )
                return await AuthenticatedMissionRecoveryAPI._respond(send, 200, result)

            if specialist_execution and method == "GET":
                raw_query = scope.get("query_string", b"")
                query = parse_qs(raw_query.decode("ascii"), strict_parsing=True) if raw_query else {}
                if set(query) - {"min_sample"} or any(len(values) != 1 for values in query.values()):
                    return await AuthenticatedMissionRecoveryAPI._respond(send, 400, {"error": "invalid_request"})
                min_sample = 3
                if "min_sample" in query:
                    value = query["min_sample"][0]
                    if not value.isascii() or not value.isdigit():
                        return await AuthenticatedMissionRecoveryAPI._respond(send, 400, {"error": "invalid_request"})
                    min_sample = int(value)
                result = await asyncio.to_thread(
                    self.outcomes.specialist_execution_report, actor_id=user.user_id,
                    mission_id=specialist_execution.group(1), min_sample=min_sample,
                )
                return await AuthenticatedMissionRecoveryAPI._respond(send, 200, result)

            if specialist_capabilities and method == "GET":
                result = await asyncio.to_thread(
                    self.outcomes.specialist_capability_coverage_report,
                    actor_id=user.user_id, mission_id=specialist_capabilities.group(1),
                )
                return await AuthenticatedMissionRecoveryAPI._respond(send, 200, result)
            return await AuthenticatedMissionRecoveryAPI._respond(send, 405, {"error": "method_not_allowed"})
        except PermissionError:
            return await AuthenticatedMissionRecoveryAPI._respond(send, 403, {"error": "mission_action_denied"})
        except KeyError:
            return await AuthenticatedMissionRecoveryAPI._respond(send, 404, {"error": "not_found"})
        except (ValueError, TypeError, UnicodeDecodeError):
            return await AuthenticatedMissionRecoveryAPI._respond(send, 400, {"error": "invalid_request"})
        except Exception as exc:
            from automation.mission_recovery_outcomes import MissionRecoveryOutcomeConflict
            if isinstance(exc, MissionRecoveryOutcomeConflict):
                return await AuthenticatedMissionRecoveryAPI._respond(send, 409, {"error": "recovery_state_conflict"})
            if isinstance(exc, (ValueError, TypeError, UnicodeDecodeError)):
                return await AuthenticatedMissionRecoveryAPI._respond(send, 400, {"error": "invalid_request"})
            return await AuthenticatedMissionRecoveryAPI._respond(send, 503, {"error": "mission_recovery_unavailable"})
