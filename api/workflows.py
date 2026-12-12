"""Authenticated owner-scoped workflow HTTP API."""
from __future__ import annotations

import asyncio
import json
import re
import uuid
from urllib.parse import parse_qs

from api.auth_headers import single_authorization_header

from automation.workflow_approval import AuthenticatedPrincipal
from automation.workflow_management import WorkflowManagementService
from automation.workflow_store import WorkflowConflict, WorkflowRunStore, WorkflowTransitionError
from automation.specialist_tool_audit import SpecialistToolAuditStore

_PREFIX = "/v1/workflows"
_RUN_ID = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
_MAX_BODY = 8_000
_SPECIALIST_MARKER = re.compile(r"^Specialist invocation: agent=([A-Za-z0-9][A-Za-z0-9_.-]{0,79}); correlation_id=([0-9a-f-]{36})$")
_MAX_TRACE_TASK_EVENTS = 20
_MAX_TRACE_AUDIT_EVENTS = 50


class AuthenticatedWorkflowAPI:
    """ASGI adapter; all resource access is delegated to WorkflowManagementService."""

    def __init__(self, app, auth_service, store: WorkflowRunStore, specialist_tool_audit_store: SpecialistToolAuditStore | None = None):
        if not isinstance(store, WorkflowRunStore):
            raise TypeError("store must be a WorkflowRunStore")
        if specialist_tool_audit_store is not None and not isinstance(specialist_tool_audit_store, SpecialistToolAuditStore):
            raise TypeError("specialist_tool_audit_store must be a SpecialistToolAuditStore")
        self.app, self.auth, self.store = app, auth_service, store
        self.specialist_tool_audit_store = specialist_tool_audit_store
        self.management = WorkflowManagementService(
            store, principal_resolver=self._principal,
            authorize=lambda principal, run, action: principal.role == "admin",
        )

    def __getattr__(self, name):
        return getattr(self.app, name)

    def _principal(self, context):
        user, token = context
        return AuthenticatedPrincipal(
            actor_id=user.user_id, session_id=token,
            permissions=user.permissions, role=user.role,
        )

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "/")
        if path != _PREFIX and not path.startswith(_PREFIX + "/"):
            await self.app(scope, receive, send)
            return
        try:
            user, token = await self._user(scope)
            if user is None:
                return await self._respond(send, 401, {"error": "authentication_required"})
            context = (user, token)
            method = scope.get("method", "GET").upper()
            if path == _PREFIX:
                if method != "GET":
                    return await self._respond(send, 405, {"error": "method_not_allowed"})
                query = self._query(scope)
                if set(query) - {"state", "limit"}:
                    return await self._respond(send, 400, {"error": "invalid_query"})
                limit = self._limit(query.get("limit", "50"))
                runs = await asyncio.to_thread(
                    self.management.list, request_context=context,
                    state=query.get("state"), limit=limit,
                )
                return await self._respond(send, 200, {"workflows": [self._run(run) for run in runs]})

            trace_match = re.fullmatch(re.escape(_PREFIX) + r"/([A-Za-z0-9_-]{16,64})/specialist-traces", path)
            if trace_match:
                if method != "GET":
                    return await self._respond(send, 405, {"error": "method_not_allowed"})
                if self.specialist_tool_audit_store is None:
                    return await self._respond(send, 503, {"error": "specialist_audit_unavailable"})
                run_id = trace_match.group(1)
                await asyncio.to_thread(self.management.get, run_id, request_context=context)
                query = self._query(scope)
                if set(query) - {"after_sequence", "limit"}:
                    return await self._respond(send, 400, {"error": "invalid_query"})
                after = self._nonnegative(query.get("after_sequence", "0"))
                limit = self._limit(query.get("limit", "20"), maximum=_MAX_TRACE_TASK_EVENTS)
                task_events = await asyncio.to_thread(
                    self.store.list_task_events, run_id, after_sequence=after, limit=limit,
                )
                traces = []
                for event in task_events:
                    if event.kind != "task.progress" or not isinstance(event.payload, dict):
                        continue
                    message = event.payload.get("message")
                    marker = _SPECIALIST_MARKER.fullmatch(message) if isinstance(message, str) else None
                    if marker is None:
                        continue
                    agent_id, correlation_id = marker.groups()
                    try:
                        if str(uuid.UUID(correlation_id)) != correlation_id:
                            continue
                    except ValueError:
                        continue
                    audit_events = await asyncio.to_thread(
                        self.specialist_tool_audit_store.list_events,
                        correlation_id=correlation_id, after_sequence=0,
                        limit=_MAX_TRACE_AUDIT_EVENTS,
                    )
                    # Bind the cross-store join to the trusted worker actor and
                    # registered agent as well as the UUID; a copied/forged
                    # checkpoint must not expose another actor's audit trace.
                    audit_events = tuple(
                        item for item in audit_events
                        if isinstance(item.get("payload"), dict)
                        and item["payload"].get("agent_id") == agent_id
                        and item["payload"].get("actor_id") == event.actor_id
                    )
                    if not any(item["event_type"] == "invocation_started" for item in audit_events):
                        continue
                    traces.append({
                        "task_event_sequence": event.sequence,
                        "agent_id": agent_id,
                        "correlation_id": correlation_id,
                        "audit_events": [{
                            "sequence": item["sequence"], "event_id": item["event_id"],
                            "event_type": item["event_type"], "outcome": item["outcome"],
                            "occurred_at": item["occurred_at"], "payload": item["payload"],
                        } for item in audit_events],
                        "audit_has_more": len(audit_events) == _MAX_TRACE_AUDIT_EVENTS,
                        "audit_next_after_sequence": audit_events[-1]["sequence"] if audit_events else 0,
                    })
                return await self._respond(send, 200, {
                    "task_id": run_id,
                    "task_events_after_sequence": after,
                    "task_events_next_after_sequence": task_events[-1].sequence if task_events else after,
                    "task_events_has_more": len(task_events) == limit,
                    "traces": traces,
                })

            match = re.fullmatch(re.escape(_PREFIX) + r"/([A-Za-z0-9_-]{16,64})(?:/(approve|cancel|retry|events))?", path)
            if match is None or not _RUN_ID.fullmatch(match.group(1)):
                return await self._respond(send, 404, {"error": "not_found"})
            run_id, action = match.groups()
            if action is None and method == "GET":
                run = await asyncio.to_thread(self.management.get, run_id, request_context=context)
                return await self._respond(send, 200, {"workflow": self._run(run)})
            if action == "events" and method == "GET":
                await asyncio.to_thread(self.management.get, run_id, request_context=context)
                query = self._query(scope)
                if set(query) - {"after_sequence", "limit"}:
                    return await self._respond(send, 400, {"error": "invalid_query"})
                after = self._nonnegative(query.get("after_sequence", "0"))
                limit = self._limit(query.get("limit", "100"), maximum=500)
                events = await asyncio.to_thread(
                    self.store.list_task_events, run_id, after_sequence=after, limit=limit,
                )
                return await self._respond(send, 200, {"events": [self._event(item) for item in events]})
            if action in {"approve", "cancel", "retry"} and method == "POST":
                payload = await self._body(receive)
                if set(payload) != {"expected_version"} or type(payload["expected_version"]) is not int or payload["expected_version"] < 0:
                    return await self._respond(send, 400, {"error": "invalid_request"})
                operation = getattr(self.management, action)
                kwargs = {"request_context": context, "expected_version": payload["expected_version"]}
                if action == "approve":
                    run = await asyncio.to_thread(operation, run_id, **kwargs)
                else:
                    run = await asyncio.to_thread(operation, run_id, **kwargs)
                return await self._respond(send, 200, {"workflow": self._run(run)})
            return await self._respond(send, 405, {"error": "method_not_allowed"})
        except PermissionError:
            return await self._respond(send, 403, {"error": "forbidden"})
        except KeyError:
            return await self._respond(send, 404, {"error": "not_found"})
        except WorkflowConflict:
            return await self._respond(send, 409, {"error": "version_conflict"})
        except WorkflowTransitionError:
            return await self._respond(send, 409, {"error": "invalid_transition"})
        except (ValueError, TypeError, UnicodeDecodeError, json.JSONDecodeError):
            return await self._respond(send, 400, {"error": "invalid_request"})
        except Exception:
            return await self._respond(send, 500, {"error": "internal_error"})

    async def _user(self, scope):
        raw_header = single_authorization_header(scope)
        if raw_header is None:
            return None, None
        raw = raw_header.decode("latin-1")
        scheme, sep, token = raw.partition(" ")
        if not sep or scheme.lower() != "bearer" or not token or len(token) > 256:
            return None, None
        user = await asyncio.to_thread(self.auth.resolve_session, token)
        return user, token

    @staticmethod
    def _run(run):
        value = {
            "run_id": run.run_id, "workflow_name": run.workflow_name,
            "state": run.state, "definition": run.definition,
            "result": run.result, "error_code": run.error_code,
            "version": run.version, "attempts": run.attempts,
            "created_at": run.created_at, "updated_at": run.updated_at,
            "lease_expires_at": run.lease_expires_at,
        }
        if run.result is not None:
            value["result_assurance"] = {
                "execution": "recorded",
                "evidence_validation": "not_performed",
                "semantic_verification": "not_performed",
                "claim": "Workflow completion records execution; it does not establish factual correctness.",
            }
        return value

    @staticmethod
    def _event(event):
        return {"event_id": event.event_id, "sequence": event.sequence,
                "kind": event.kind, "actor_id": event.actor_id,
                "payload": event.payload, "created_at": event.created_at}

    @staticmethod
    def _limit(raw, maximum=100):
        value = AuthenticatedWorkflowAPI._nonnegative(raw)
        if not 1 <= value <= maximum:
            raise ValueError("limit out of range")
        return value

    @staticmethod
    def _nonnegative(raw):
        if not isinstance(raw, str) or not re.fullmatch(r"[0-9]{1,4}", raw):
            raise ValueError("invalid integer")
        return int(raw)

    @staticmethod
    def _query(scope):
        raw = scope.get("query_string", b"")
        if not isinstance(raw, bytes) or len(raw) > 2048:
            raise ValueError("query too large")
        parsed = parse_qs(raw.decode("ascii"), keep_blank_values=True, strict_parsing=True)
        if any(len(values) != 1 for values in parsed.values()):
            raise ValueError("duplicate query parameter")
        return {key: values[0] for key, values in parsed.items()}

    @staticmethod
    async def _body(receive):
        data = bytearray()
        while True:
            event = await receive()
            if event.get("type") == "http.disconnect":
                raise ValueError("client disconnected")
            if event.get("type") != "http.request":
                continue
            data.extend(event.get("body", b""))
            if len(data) > _MAX_BODY:
                raise ValueError("request too large")
            if not event.get("more_body", False):
                break
        value = json.loads(data.decode("utf-8") or "{}")
        if not isinstance(value, dict):
            raise ValueError("object required")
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
