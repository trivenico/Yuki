"""Authenticated API for immutable mission evidence and quality-gate reports."""
from __future__ import annotations

import asyncio
import json
import re
from typing import Any

from automation.mission_evidence_store import MissionEvidenceConflict, MissionEvidenceStore
from automation.mission_quality_gate import MissionQualityGateService
from core.auth import BuiltInAuthService

_MISSION = r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}"
_SNAPSHOT = r"[0-9a-f]{32}"
_KEY = re.compile(r"^[A-Za-z0-9._:-]{8,128}$")


class AuthenticatedMissionQualityAPI:
    """Expose owner-scoped evidence capture and read-only quality reports."""

    def __init__(
        self, app: Any, auth_service: BuiltInAuthService,
        evidence: MissionEvidenceStore, quality_gate: MissionQualityGateService,
    ):
        if not isinstance(auth_service, BuiltInAuthService):
            raise TypeError("auth_service must be a BuiltInAuthService")
        if not isinstance(evidence, MissionEvidenceStore):
            raise TypeError("evidence must be a MissionEvidenceStore")
        if not isinstance(quality_gate, MissionQualityGateService):
            raise TypeError("quality_gate must be a MissionQualityGateService")
        if quality_gate.evidence is not evidence:
            raise ValueError("quality gate must use the exact configured evidence store")
        self.app, self.auth, self.evidence, self.quality_gate = (
            app, auth_service, evidence, quality_gate,
        )

    def __getattr__(self, name):
        return getattr(self.app, name)

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "/")
        capture = re.fullmatch(
            rf"/v1/missions/({_MISSION})/evidence-snapshots", path,
        )
        snapshot = re.fullmatch(
            rf"/v1/missions/({_MISSION})/evidence-snapshots/({_SNAPSHOT})", path,
        )
        quality = re.fullmatch(
            rf"/v1/missions/({_MISSION})/evidence-snapshots/({_SNAPSHOT})/quality", path,
        )
        if not any((capture, snapshot, quality)):
            await self.app(scope, receive, send)
            return
        user = await self._user(scope)
        if user is None:
            return await self._respond(send, 401, {"error": "authentication_required"})
        method = scope.get("method", "GET").upper()
        try:
            if capture and method == "POST":
                payload = await self._body(receive)
                if payload:
                    return await self._respond(send, 400, {"error": "invalid_request"})
                key = self._header(scope, b"idempotency-key")
                if key is None or not _KEY.fullmatch(key):
                    return await self._respond(send, 400, {"error": "idempotency_key_required"})
                result = await asyncio.to_thread(
                    self.evidence.capture, actor_id=user.user_id,
                    mission_id=capture.group(1), idempotency_key=key,
                )
                view = result["snapshot"]
                return await self._respond(send, 200 if result["replayed"] else 201, {
                    "snapshot_id": result["snapshot_id"],
                    "snapshot_sha256": result["snapshot_sha256"],
                    "replayed": result["replayed"],
                    "status": view["status"],
                    "finding_count": len(view["findings"]),
                    "incomplete_subtasks": view["incomplete_subtasks"],
                    "failed_subtasks": view["failed_subtasks"],
                    "requires_human_review": True,
                })
            if snapshot and method == "GET":
                result = await asyncio.to_thread(
                    self.evidence.get, actor_id=user.user_id,
                    snapshot_id=snapshot.group(2),
                )
                if result["snapshot"]["mission_id"] != snapshot.group(1):
                    return await self._respond(send, 404, {"error": "not_found"})
                return await self._respond(send, 200, {"evidence": result})
            if quality and method == "GET":
                report = await asyncio.to_thread(
                    self.quality_gate.report, actor_id=user.user_id,
                    snapshot_id=quality.group(2),
                )
                if report["mission_id"] != quality.group(1):
                    return await self._respond(send, 404, {"error": "not_found"})
                return await self._respond(send, 200, {"quality_gate": report})
            return await self._respond(send, 405, {"error": "method_not_allowed"})
        except PermissionError:
            return await self._respond(send, 403, {"error": "mission_action_denied"})
        except KeyError:
            return await self._respond(send, 404, {"error": "not_found"})
        except MissionEvidenceConflict:
            return await self._respond(send, 409, {"error": "evidence_conflict"})
        except (ValueError, TypeError, UnicodeDecodeError):
            return await self._respond(send, 400, {"error": "invalid_request"})
        except Exception:
            return await self._respond(send, 503, {"error": "mission_quality_unavailable"})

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
