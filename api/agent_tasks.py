"""Authenticated owner-scoped API for approval-gated Brain tasks."""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
from collections.abc import Mapping
from urllib.parse import parse_qs

from api.auth_headers import single_authorization_header
from core.executive import ExecutivePlanner
from core.task_execution_runtime import TaskExecutionRuntime
from core.task_plan_results import validate_step_result_projection

_PREFIX = "/v1/agent/tasks"
_TASK_ID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
_MAX_BODY = 8_000


class AuthenticatedAgentTaskAPI:
    """Expose task submission, owner approval, status, and events.

    Owner identity is derived exclusively from the authenticated session.
    The host authorization callback is the authority for plan submission;
    this API never accepts owner/session identifiers in request bodies.
    """

    def __init__(
        self, app, auth_service, task_runtime: TaskExecutionRuntime,
        executive_planner: ExecutivePlanner, authorize_plan_submission,
    ):
        if not isinstance(task_runtime, TaskExecutionRuntime):
            raise TypeError("task_runtime must be a TaskExecutionRuntime")
        if not isinstance(executive_planner, ExecutivePlanner):
            raise TypeError("executive_planner must be an ExecutivePlanner")
        if not callable(authorize_plan_submission):
            raise TypeError("authorize_plan_submission must be callable")
        self.app = app
        self.auth = auth_service
        self.runtime = task_runtime
        self.planner = executive_planner
        self.authorize_plan_submission = authorize_plan_submission

    def __getattr__(self, name):
        return getattr(self.app, name)

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "/")
        if path != _PREFIX and not path.startswith(_PREFIX + "/"):
            await self.app(scope, receive, send)
            return
        try:
            user, session_token = await self._user(scope)
            if user is None:
                return await self._respond(send, 401, {"error": "authentication_required"})
            method = scope.get("method", "GET").upper()
            if path == _PREFIX:
                if method == "POST":
                    payload = await self._body(receive)
                    if set(payload) != {"goal", "idempotency_key"}:
                        return await self._respond(send, 400, {"error": "invalid_request"})
                    goal = payload["goal"]
                    key = payload["idempotency_key"]
                    if (not isinstance(goal, str) or not goal.strip() or len(goal) > 2000
                            or not isinstance(key, str) or not key.strip() or len(key) > 200):
                        return await self._respond(send, 400, {"error": "invalid_request"})
                    task = await asyncio.to_thread(
                        self.planner.submit_proposal_for_approval,
                        self.planner.propose(goal),
                        task_execution_runtime=self.runtime,
                        actor_id=user.user_id,
                        session_id=session_token,
                        idempotency_key=key,
                        authorize=lambda actor, action, digest: (
                            self.authorize_plan_submission(user, action, digest) is True
                        ),
                    )
                    return await self._respond(send, 202, {"task": self._task(task)})
                if method == "GET":
                    query = self._query(scope)
                    if set(query) - {"status", "limit"}:
                        return await self._respond(send, 400, {"error": "invalid_query"})
                    limit = self._limit(query.get("limit", "50"), maximum=100)
                    tasks = await asyncio.to_thread(
                        self.runtime.task_store.list_tasks_for_owner,
                        owner_id=user.user_id, session_id=session_token,
                        status=query.get("status"), limit=limit,
                        task_type=self.runtime.agent_task_type,
                    )
                    return await self._respond(send, 200, {"tasks": [self._task(item) for item in tasks]})
                return await self._respond(send, 405, {"error": "method_not_allowed"})

            match = re.fullmatch(
                re.escape(_PREFIX) + r"/([0-9a-f-]{36})(?:/(approve|cancel|events))?", path
            )
            if match is None or not _TASK_ID.fullmatch(match.group(1)):
                return await self._respond(send, 404, {"error": "not_found"})
            task_id, action = match.groups()
            if action is None and method == "GET":
                task = await asyncio.to_thread(
                    self.runtime.task_store.get_for_owner, task_id,
                    owner_id=user.user_id, session_id=session_token,
                    task_type=self.runtime.agent_task_type,
                )
                return await self._respond(
                    send, 200 if task else 404,
                    {"task": self._task(task)} if task else {"error": "not_found"},
                )
            if action == "events" and method == "GET":
                query = self._query(scope)
                if set(query) - {"after_sequence", "limit"}:
                    return await self._respond(send, 400, {"error": "invalid_query"})
                after = self._sequence(query.get("after_sequence", "0"))
                limit = self._limit(query.get("limit", "100"), maximum=199)
                events = await asyncio.to_thread(
                    self.runtime.task_store.events_for_owner, task_id,
                    owner_id=user.user_id, session_id=session_token,
                    after_sequence=after, limit=limit + 1,
                    task_type=self.runtime.agent_task_type,
                )
                if events is None:
                    return await self._respond(send, 404, {"error": "not_found"})
                has_more = len(events) > limit
                events = events[:limit]
                next_after = events[-1]["sequence"] if events else after
                return await self._respond(send, 200, {
                    "events": events, "has_more": has_more,
                    "next_after_sequence": next_after,
                })
            if action in {"approve", "cancel"} and method == "POST":
                payload = await self._body(receive)
                if payload:
                    return await self._respond(send, 400, {"error": "invalid_request"})
                if action == "approve":
                    task = await asyncio.to_thread(
                        self.runtime.task_store.approve_owner_task, task_id,
                        owner_id=user.user_id, session_id=session_token,
                        task_type=self.runtime.agent_task_type,
                    )
                else:
                    task = await asyncio.to_thread(
                        self.runtime.task_store.cancel_for_owner, task_id,
                        owner_id=user.user_id, session_id=session_token,
                        task_type=self.runtime.agent_task_type,
                    )
                return await self._respond(send, 200, {"task": self._task(task)})
            return await self._respond(send, 405, {"error": "method_not_allowed"})
        except PermissionError:
            return await self._respond(send, 403, {"error": "forbidden"})
        except KeyError:
            return await self._respond(send, 404, {"error": "not_found"})
        except ValueError as exc:
            message = str(exc).lower()
            if any(marker in message for marker in (
                "version", "state", "awaiting", "queued", "running",
                "concurrently", "changed", "approved",
            )):
                return await self._respond(send, 409, {"error": "invalid_transition"})
            return await self._respond(send, 400, {"error": "invalid_request"})
        except (TypeError, UnicodeDecodeError, json.JSONDecodeError):
            return await self._respond(send, 400, {"error": "invalid_request"})
        except Exception:
            return await self._respond(send, 500, {"error": "internal_error"})

    async def _user(self, scope):
        raw_header = single_authorization_header(scope)
        if raw_header is None:
            return None, None
        raw = raw_header.decode("latin-1")
        scheme, separator, token = raw.partition(" ")
        if not separator or scheme.lower() != "bearer" or not token or len(token) > 256:
            return None, None
        user = await asyncio.to_thread(self.auth.resolve_session, token)
        return user, token

    @staticmethod
    def _validate_proposal_binding(binding, payload):
        """Verify persisted proposal metadata before exposing it to an API client."""
        if not isinstance(binding, Mapping) or set(binding) != {
            "schema_version", "goal", "request_digest", "proposal_digest",
            "task_plan_digest", "proposal_tasks",
        }:
            raise RuntimeError("executive proposal binding schema is invalid")
        if type(binding.get("schema_version")) is not int or binding["schema_version"] != 1:
            raise RuntimeError("executive proposal binding version is invalid")
        goal = binding.get("goal")
        tasks = binding.get("proposal_tasks")
        if not isinstance(goal, str) or not goal.strip() or goal != goal.strip() or len(goal) > 2000:
            raise RuntimeError("executive proposal goal is invalid")
        if not isinstance(tasks, list) or not 1 <= len(tasks) <= 5:
            raise RuntimeError("executive proposal tasks are invalid")
        for item in tasks:
            if not isinstance(item, dict) or set(item) != {
                "task_id", "description", "required_capabilities", "depends_on",
                "requires_approval",
            }:
                raise RuntimeError("executive proposal task schema is invalid")
            if (not isinstance(item["task_id"], str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}", item["task_id"])
                    or not isinstance(item["description"], str) or not item["description"].strip()
                    or len(item["description"]) > 1000
                    or not isinstance(item["required_capabilities"], list)
                    or any(not isinstance(x, str) or not x.strip() or len(x) > 100 for x in item["required_capabilities"])
                    or len(set(item["required_capabilities"])) != len(item["required_capabilities"])
                    or not isinstance(item["depends_on"], list)
                    or any(not isinstance(x, str) or not x.strip() or len(x) > 64 for x in item["depends_on"])
                    or len(set(item["depends_on"])) != len(item["depends_on"])
                    or type(item["requires_approval"]) is not bool):
                raise RuntimeError("executive proposal task fields are invalid")
        ids = [item["task_id"] for item in tasks]
        if len(set(ids)) != len(ids) or any(dep not in ids for item in tasks for dep in item["depends_on"]):
            raise RuntimeError("executive proposal task graph is invalid")
        request_digest = hashlib.sha256(goal.encode("utf-8")).hexdigest()
        proposal_payload = {
            "schema": "yuki.capability-plan-proposal.v1",
            "goal": goal,
            "tasks": [{
                "task_id": item["task_id"],
                "description": item["description"],
                "required_capabilities": item["required_capabilities"],
                "depends_on": item["depends_on"],
                "requires_approval": item["requires_approval"],
            } for item in tasks],
        }
        encoded = json.dumps(proposal_payload, ensure_ascii=False, sort_keys=True,
                             separators=(",", ":"), allow_nan=False).encode("utf-8")
        proposal_digest = hashlib.sha256(encoded).hexdigest()
        plan = payload.get("task_plan") if isinstance(payload, Mapping) else None
        try:
            from core.task_plan import validate_task_plan
            canonical_plan = validate_task_plan(plan)
            plan_encoded = json.dumps(canonical_plan, ensure_ascii=False, sort_keys=True,
                                      separators=(",", ":"), allow_nan=False).encode("utf-8")
        except (TypeError, ValueError) as exc:
            raise RuntimeError("executive task plan is invalid") from exc
        plan_digest = hashlib.sha256(plan_encoded).hexdigest()
        if (binding.get("request_digest") != request_digest
                or binding.get("proposal_digest") != proposal_digest
                or binding.get("task_plan_digest") != plan_digest
                or [step["id"] for step in canonical_plan["steps"]] != ids
                or any(step["title"] != item["description"].strip()
                       or step["depends_on"] != item["depends_on"]
                       for step, item in zip(canonical_plan["steps"], tasks))):
            raise RuntimeError("executive proposal digest or task-plan binding mismatch")
        return {"goal": goal, "proposal_digest": proposal_digest, "tasks": tasks}

    @staticmethod
    def _task(task):
        if task is None:
            return None
        value = {
            key: task.get(key) for key in (
                "id", "task_id", "task_type", "status", "created_at", "updated_at",
                "deadline_at", "max_attempts", "attempts", "approval_required",
                "approved", "awaiting_tool_approval", "cancel_requested",
                "result", "result_bytes", "error",
            ) if key in task
        }
        payload = task.get("payload")
        binding = payload.get("executive_proposal_binding") if isinstance(payload, dict) else None
        result = value.get("result")
        if isinstance(result, Mapping) and (
            "task_plan_step_results" in result
            or "task_plan_step_result_records_omitted" in result
        ):
            if (not isinstance(binding, Mapping)
                    or type(binding.get("schema_version")) is not int
                    or binding.get("schema_version") != 1
                    or not isinstance(binding.get("task_plan_digest"), str)):
                raise RuntimeError("task-plan result has no trusted proposal binding")
            try:
                records = validate_step_result_projection(
                    result.get("task_plan_step_results", {}),
                    task_id=task.get("id"),
                    omitted_step_ids=result.get("task_plan_step_result_records_omitted", []),
                )
                if any(record.get("plan_digest") != binding["task_plan_digest"]
                       for record in records.values()):
                    raise ValueError("task-plan result digest does not match its proposal")
            except (TypeError, ValueError) as exc:
                raise RuntimeError("task-plan result integrity validation failed") from exc
            value["result"]["task_plan_step_results"] = records
        if binding is not None:
            try:
                value["proposal"] = AuthenticatedAgentTaskAPI._validate_proposal_binding(
                    binding, payload,
                )
            except (TypeError, ValueError, RuntimeError) as exc:
                raise RuntimeError("executive proposal integrity validation failed") from exc
            task_status = task.get("status")
            execution_state = {
                "queued": "not_started",
                "pending": "not_started",
                "running": "in_progress",
                "succeeded": "recorded",
                "completed": "recorded",
                "failed": "failed",
                "cancelled": "cancelled",
                "recovery_required": "recovery_required",
            }.get(task_status, "unknown")
            approval_state = (
                "granted" if task.get("approved") is True else
                "required" if task.get("approval_required") is True else
                "not_required"
            )
            value["proposal_assurance"] = {
                "state": "proposal_only",
                "execution": execution_state,
                "evidence_validation": "not_performed",
                "semantic_verification": "not_performed",
                "approval": approval_state,
                "claim": "This is a planner-generated proposal; execution state is reported separately and does not establish factual correctness.",
            }
        if "payload_bytes" in task:
            value["payload_bytes"] = task["payload_bytes"]
        if value.get("result") is not None:
            result_execution_state = {
                "queued": "not_started",
                "pending": "not_started",
                "running": "in_progress",
                "succeeded": "recorded",
                "completed": "recorded",
                "failed": "failed",
                "cancelled": "cancelled",
                "recovery_required": "recovery_required",
            }.get(task.get("status"), "unknown")
            value["result_assurance"] = {
                "execution": result_execution_state,
                "task_status": task.get("status", "unknown"),
                "evidence_validation": "not_performed",
                "semantic_verification": "not_performed",
                "claim": "Task output is execution data; it does not establish factual correctness.",
            }
        return value

    @staticmethod
    def _limit(raw, *, maximum):
        value = AuthenticatedAgentTaskAPI._nonnegative(raw)
        if not 1 <= value <= maximum:
            raise ValueError("limit out of range")
        return value

    @staticmethod
    def _nonnegative(raw):
        if not isinstance(raw, str) or not re.fullmatch(r"[0-9]{1,6}", raw):
            raise ValueError("invalid integer")
        return int(raw)

    @staticmethod
    def _sequence(raw):
        # SQLite AUTOINCREMENT uses a signed 64-bit sequence. Long-lived task
        # histories must not inherit the six-digit bound used for page limits.
        if not isinstance(raw, str) or not re.fullmatch(r"[0-9]{1,19}", raw):
            raise ValueError("invalid event sequence")
        value = int(raw)
        if value > 9_223_372_036_854_775_807:
            raise ValueError("event sequence out of range")
        return value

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
