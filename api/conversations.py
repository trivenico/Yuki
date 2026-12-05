"""Dependency-free ASGI HTTP API for authenticated Yuki conversations.

Account creation/bootstrap is intentionally out of band. The embedding
application constructs auth, provider, guarded tools and conversation services.
No request-supplied owner IDs or tool schemas are trusted.
"""
from __future__ import annotations

import asyncio
import json
import re
import queue
import threading
from urllib.parse import parse_qs
from typing import Any, Callable

from core.auth import AuthenticationError, BuiltInAuthService
from core.conversation_service import ConversationService
from core.conversation_store import (
    ConversationConflict,
    ConversationNotFound,
    ConversationError,
)
from dataclasses import asdict
from learning.control_plane import LearningControlPlane
from learning.improvement_proposals import ImprovementProposalStore
from learning.proposal_review import ProposalReviewEngine
from automation.agent_coordinator import AgentPlanError, SpecialistAgentCoordinator, SubtaskSpec
from automation.mission_proposals import MissionProposalStore
from automation.mission_materializer import MissionMaterializer
from automation.mission_intelligence import MissionDraft, parse_untrusted_mission_draft
from automation.delegation_loop import DelegationLoop
from automation.independent_review_reconciliation import IndependentReviewReconciler
from automation.independent_review_successors import (
    ReviewSuccessorConflict, ReviewSuccessorProposalStore,
)
from automation.successor_review_materializer import (
    SuccessorReviewMaterializationDenied, SuccessorReviewMaterializer,
)
from automation.successor_review_reconciliation import (
    SuccessorReviewReconciliationConflict, SuccessorReviewReconciler,
)
from automation.workflow_store import WorkflowConflict, WorkflowTransitionError
from automation.task_runtime import TaskRuntime
from automation.worker_health_store import WorkerHealthEventStore

_MAX_BODY_BYTES = 24_000
_CONVERSATION_ID = re.compile(r"^[A-Za-z0-9-]{16,64}$")


class YukiConversationAPI:
    """Small ASGI 3 application for login, logout and persistent chat."""

    def __init__(
        self,
        auth_service: BuiltInAuthService,
        conversation_service: ConversationService,
        *,
        tools_for_user: Callable[[Any], list[dict[str, Any]]] | None = None,
        provider_catalog: Callable[[], list[dict[str, Any]]] | None = None,
        provider_selector: Callable[[str], dict[str, Any]] | None = None,
        learning_control: LearningControlPlane | None = None,
        improvement_proposals: ImprovementProposalStore | None = None,
        proposal_reviews: ProposalReviewEngine | None = None,
        agent_coordinator: SpecialistAgentCoordinator | None = None,
        mission_proposals: MissionProposalStore | None = None,
        mission_draft_generator: Callable[[str], MissionDraft] | None = None,
        mission_materializer: MissionMaterializer | None = None,
        delegation_loop: DelegationLoop | None = None,
        task_runtime: TaskRuntime | None = None,
        worker_event_store: WorkerHealthEventStore | None = None,
        worker_event_owner_id: str | None = None,
        independent_review_reconciler: IndependentReviewReconciler | None = None,
        review_successor_store: ReviewSuccessorProposalStore | None = None,
        successor_review_materializer: SuccessorReviewMaterializer | None = None,
        successor_review_reconciler: SuccessorReviewReconciler | None = None,
    ):
        if not isinstance(auth_service, BuiltInAuthService):
            raise TypeError("auth_service must be a BuiltInAuthService.")
        if not isinstance(conversation_service, ConversationService):
            raise TypeError("conversation_service must be a ConversationService.")
        if tools_for_user is not None and not callable(tools_for_user):
            raise TypeError("tools_for_user must be callable.")
        self.auth = auth_service
        self.conversations = conversation_service
        self.tools_for_user = tools_for_user or (lambda user: [])
        if provider_catalog is not None and not callable(provider_catalog):
            raise TypeError("provider_catalog must be callable")
        self.provider_catalog = provider_catalog or (lambda: [])
        if provider_selector is not None and not callable(provider_selector):
            raise TypeError("provider_selector must be callable")
        self.provider_selector = provider_selector
        learning_dependencies = (learning_control, improvement_proposals, proposal_reviews)
        if any(item is not None for item in learning_dependencies) and not all(
            item is not None for item in learning_dependencies
        ):
            raise ValueError("learning control, proposal store and review engine must be configured together")
        if learning_control is not None and not isinstance(learning_control, LearningControlPlane):
            raise TypeError("learning_control must be a LearningControlPlane")
        if improvement_proposals is not None and not isinstance(improvement_proposals, ImprovementProposalStore):
            raise TypeError("improvement_proposals must be an ImprovementProposalStore")
        if proposal_reviews is not None and not isinstance(proposal_reviews, ProposalReviewEngine):
            raise TypeError("proposal_reviews must be a ProposalReviewEngine")
        self.learning_control = learning_control
        self.improvement_proposals = improvement_proposals
        if agent_coordinator is not None and not isinstance(agent_coordinator, SpecialistAgentCoordinator):
            raise TypeError("agent_coordinator must be a SpecialistAgentCoordinator")
        self.agent_coordinator = agent_coordinator
        if mission_proposals is not None and not isinstance(mission_proposals, MissionProposalStore):
            raise TypeError("mission_proposals must be a MissionProposalStore")
        self.mission_proposals = mission_proposals
        if mission_materializer is not None and not isinstance(mission_materializer, MissionMaterializer):
            raise TypeError("mission_materializer must be a MissionMaterializer")
        self.mission_materializer = mission_materializer
        if delegation_loop is not None and not isinstance(delegation_loop, DelegationLoop):
            raise TypeError("delegation_loop must be a DelegationLoop")
        self.delegation_loop = delegation_loop
        if task_runtime is not None and not isinstance(task_runtime, TaskRuntime):
            raise TypeError("task_runtime must be a TaskRuntime")
        self.task_runtime = task_runtime
        if worker_event_store is not None and not isinstance(worker_event_store, WorkerHealthEventStore):
            raise TypeError("worker_event_store must be a WorkerHealthEventStore")
        if worker_event_store is not None and (not isinstance(worker_event_owner_id, str) or not worker_event_owner_id.strip()):
            raise ValueError("worker_event_owner_id is required with worker_event_store")
        self.worker_event_store = worker_event_store
        self.worker_event_owner_id = worker_event_owner_id.strip() if isinstance(worker_event_owner_id, str) else None
        if independent_review_reconciler is not None and not isinstance(independent_review_reconciler, IndependentReviewReconciler):
            raise TypeError("independent_review_reconciler must be an IndependentReviewReconciler")
        self.independent_review_reconciler = independent_review_reconciler
        if review_successor_store is not None and not isinstance(review_successor_store, ReviewSuccessorProposalStore):
            raise TypeError("review_successor_store must be a ReviewSuccessorProposalStore")
        if successor_review_materializer is not None and not isinstance(successor_review_materializer, SuccessorReviewMaterializer):
            raise TypeError("successor_review_materializer must be a SuccessorReviewMaterializer")
        if (review_successor_store is None) != (successor_review_materializer is None):
            raise ValueError("successor proposal store and task materializer must be configured together")
        if successor_review_materializer is not None and successor_review_materializer.store is not review_successor_store:
            raise ValueError("successor task materializer must use the configured proposal store")
        self.review_successor_store = review_successor_store
        self.successor_review_materializer = successor_review_materializer
        if successor_review_reconciler is not None and not isinstance(successor_review_reconciler, SuccessorReviewReconciler):
            raise TypeError("successor_review_reconciler must be a SuccessorReviewReconciler")
        if successor_review_reconciler is not None and (
            successor_review_reconciler.proposal_store is not review_successor_store
        ):
            raise ValueError("successor reconciler must use the configured proposal store")
        self.successor_review_reconciler = successor_review_reconciler
        if mission_draft_generator is not None and not callable(mission_draft_generator):
            raise TypeError("mission_draft_generator must be callable")
        self.mission_draft_generator = mission_draft_generator
        self.proposal_reviews = proposal_reviews
        self._active_lock = threading.Lock()
        self._active_generations: dict[tuple[str, str, str], threading.Event] = {}

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            raise RuntimeError("YukiConversationAPI supports HTTP ASGI scopes only.")
        method = scope.get("method", "GET").upper()
        path = scope.get("path", "/")
        try:
            if method == "POST" and path == "/v1/auth/login":
                payload = await self._body(receive)
                if set(payload) != {"username", "password"}:
                    return await self._respond(send, 400, {"error": "invalid_request"})
                allowed = await asyncio.to_thread(
                    self.auth.allow_login_attempt, payload["username"],
                )
                if not allowed:
                    return await self._respond(
                        send, 429, {"error": "login_rate_limited"},
                        extra_headers=[(b"retry-after", b"60")],
                    )
                try:
                    issued = await asyncio.to_thread(
                        self.auth.authenticate, payload["username"], payload["password"]
                    )
                except (AuthenticationError, ValueError):
                    return await self._respond(send, 401, {"error": "invalid_credentials"})
                return await self._respond(send, 200, {
                    "access_token": issued.token,
                    "token_type": "Bearer",
                    "expires_at": issued.expires_at,
                    "user": {
                        "user_id": issued.user.user_id,
                        "username": issued.user.username,
                        "role": issued.user.role,
                    },
                })

            if method == "POST" and path == "/v1/auth/logout":
                user, token = await self._principal(scope)
                if user is None:
                    return await self._respond(send, 401, {"error": "authentication_required"})
                await asyncio.to_thread(self.auth.revoke_session, token)
                return await self._respond(send, 200, {"logged_out": True})

            user, session_id = await self._principal(scope)
            if user is None:
                return await self._respond(send, 401, {"error": "authentication_required"})

            if method == "GET" and path == "/v1/learning/control":
                if user.role != "admin":
                    return await self._respond(send, 403, {"error": "administrator_required"})
                if self.learning_control is None:
                    return await self._respond(send, 503, {"error": "learning_control_unavailable"})
                try:
                    status = await asyncio.to_thread(self.learning_control.status, actor_id=user.user_id)
                except PermissionError:
                    return await self._respond(send, 403, {"error": "learning_control_forbidden"})
                return await self._respond(send, 200, status)

            dismiss_match = re.fullmatch(r"/v1/learning/proposals/([A-Za-z0-9-]{28})/dismiss", path)
            if dismiss_match and method == "POST":
                if user.role != "admin":
                    return await self._respond(send, 403, {"error": "administrator_required"})
                if self.improvement_proposals is None:
                    return await self._respond(send, 503, {"error": "learning_control_unavailable"})
                payload = await self._body(receive)
                if payload != {"confirm": True}:
                    return await self._respond(send, 400, {"error": "explicit_confirmation_required"})
                try:
                    await asyncio.to_thread(
                        self.learning_control.authorize_action,
                        actor_id=user.user_id, action="learning:dismiss",
                    )
                except PermissionError:
                    return await self._respond(send, 403, {"error": "learning_control_forbidden"})
                dismissed = await asyncio.to_thread(
                    self.improvement_proposals.dismiss, dismiss_match.group(1), actor_id=user.user_id,
                )
                return await self._respond(send, 200, {"proposal": asdict(dismissed)})

            if method == "GET" and path == "/v1/learning/proposals":
                if user.role != "admin":
                    return await self._respond(send, 403, {"error": "administrator_required"})
                if self.improvement_proposals is None:
                    return await self._respond(send, 503, {"error": "learning_control_unavailable"})
                try:
                    await asyncio.to_thread(
                        self.learning_control.authorize_action,
                        actor_id=user.user_id, action="learning:read",
                    )
                except PermissionError:
                    return await self._respond(send, 403, {"error": "learning_control_forbidden"})
                proposals = await asyncio.to_thread(self._list_learning_proposals)
                return await self._respond(send, 200, {"proposals": proposals})

            if method == "GET" and path == "/v1/learning/reviews":
                if user.role != "admin":
                    return await self._respond(send, 403, {"error": "administrator_required"})
                if self.proposal_reviews is None:
                    return await self._respond(send, 503, {"error": "learning_control_unavailable"})
                try:
                    await asyncio.to_thread(
                        self.learning_control.authorize_action,
                        actor_id=user.user_id, action="learning:read",
                    )
                except PermissionError:
                    return await self._respond(send, 403, {"error": "learning_control_forbidden"})
                packets = await asyncio.to_thread(self.proposal_reviews.list_packets, limit=100)
                return await self._respond(send, 200, {"reviews": [asdict(packet) for packet in packets]})

            if method == "POST" and path in {"/v1/learning/pause", "/v1/learning/resume"}:
                if user.role != "admin":
                    return await self._respond(send, 403, {"error": "administrator_required"})
                if self.learning_control is None:
                    return await self._respond(send, 503, {"error": "learning_control_unavailable"})
                payload = await self._body(receive)
                if payload != {"confirm": True}:
                    return await self._respond(send, 400, {"error": "explicit_confirmation_required"})
                action = self.learning_control.pause if path.endswith("/pause") else self.learning_control.resume
                try:
                    status = await asyncio.to_thread(action, actor_id=user.user_id)
                except PermissionError:
                    return await self._respond(send, 403, {"error": "learning_control_forbidden"})
                return await self._respond(send, 200, status)

            if method == "GET" and path == "/v1/workers/events":
                if self.worker_event_store is None:
                    return await self._respond(send, 503, {"error": "worker_events_unavailable"})
                if user.role != "admin" or user.user_id != self.worker_event_owner_id:
                    return await self._respond(send, 403, {"error": "worker_events_forbidden"})
                try:
                    query = parse_qs(scope.get("query_string", b"").decode("ascii"), strict_parsing=True)
                    if set(query) - {"after_sequence", "limit"} or any(len(values) != 1 for values in query.values()):
                        raise ValueError("invalid worker event query")
                    after_sequence = int(query.get("after_sequence", ["0"])[0])
                    limit = int(query.get("limit", ["50"])[0])
                    if after_sequence < 0 or not 1 <= limit <= 100:
                        raise ValueError("worker event query out of range")
                except (UnicodeDecodeError, ValueError):
                    return await self._respond(send, 400, {"error": "invalid_worker_event_query"})
                try:
                    events = await asyncio.to_thread(
                        self.worker_event_store.list_for_owner,
                        owner_id=self.worker_event_owner_id,
                        after_sequence=after_sequence,
                        limit=limit,
                    )
                except (ValueError, RuntimeError):
                    return await self._respond(send, 503, {"error": "worker_events_unavailable"})
                return await self._respond(send, 200, {
                    "events": [{
                        "sequence": event.sequence,
                        "worker_id": event.worker_id,
                        "kind": event.kind,
                        "actor_id": event.actor_id,
                        "occurred_at": event.occurred_at,
                        "metadata": event.metadata,
                    } for event in events],
                    "count": len(events),
                    "after_sequence": after_sequence,
                    "limit": limit,
                })

            task_cancel_match = re.fullmatch(r"/v1/tasks/([A-Za-z0-9][A-Za-z0-9_.:@/-]{0,127})/cancel", path)
            if method == "POST" and task_cancel_match:
                if self.task_runtime is None:
                    return await self._respond(send, 503, {"error": "task_runtime_unavailable"})
                payload = await self._body(receive)
                if set(payload) != {"confirm", "expected_version"} or payload.get("confirm") is not True:
                    return await self._respond(send, 400, {"error": "explicit_confirmation_and_version_required"})
                try:
                    task = await asyncio.to_thread(
                        self.task_runtime.cancel_pending,
                        actor_id=user.user_id,
                        task_id=task_cancel_match.group(1),
                        expected_version=payload["expected_version"],
                    )
                except PermissionError:
                    return await self._respond(send, 403, {"error": "task_cancel_forbidden"})
                except KeyError:
                    return await self._respond(send, 404, {"error": "not_found"})
                except WorkflowConflict:
                    return await self._respond(send, 409, {"error": "task_version_conflict"})
                except WorkflowTransitionError:
                    return await self._respond(send, 409, {"error": "task_not_cancellable"})
                except ValueError:
                    return await self._respond(send, 400, {"error": "invalid_task_cancellation"})
                except RuntimeError:
                    return await self._respond(send, 503, {"error": "task_cancellation_unavailable"})
                return await self._respond(send, 200, {
                    "task_id": task.task_id,
                    "state": task.state,
                    "version": task.version,
                    "cancelled": task.state == "cancelled",
                    "execution_stopped": False,
                })

            task_events_match = re.fullmatch(r"/v1/tasks/([A-Za-z0-9][A-Za-z0-9_.:@/-]{0,127})/events", path)
            if method == "GET" and task_events_match:
                if self.task_runtime is None:
                    return await self._respond(send, 503, {"error": "task_runtime_unavailable"})
                try:
                    query = parse_qs(scope.get("query_string", b"").decode("ascii"), strict_parsing=True)
                    if set(query) - {"after_sequence", "limit"} or any(len(values) != 1 for values in query.values()):
                        raise ValueError("invalid event query")
                    after_sequence = int(query.get("after_sequence", ["0"])[0])
                    limit = int(query.get("limit", ["100"])[0])
                    if after_sequence < 0 or not 1 <= limit <= 100:
                        raise ValueError("event query out of range")
                except (UnicodeDecodeError, ValueError):
                    return await self._respond(send, 400, {"error": "invalid_event_query"})
                try:
                    events = await asyncio.to_thread(
                        self.task_runtime.events,
                        actor_id=user.user_id,
                        task_id=task_events_match.group(1),
                        after_sequence=after_sequence,
                        limit=limit,
                    )
                except PermissionError:
                    return await self._respond(send, 403, {"error": "task_read_forbidden"})
                except (KeyError, ValueError):
                    return await self._respond(send, 404, {"error": "not_found"})
                except RuntimeError:
                    return await self._respond(send, 503, {"error": "task_events_unavailable"})
                return await self._respond(send, 200, {
                    "events": [{
                        "event_id": event.event_id,
                        "task_id": event.task_id,
                        "sequence": event.sequence,
                        "kind": event.kind,
                        "actor_id": event.actor_id,
                        "created_at": event.created_at,
                    } for event in events],
                    "count": len(events),
                    "after_sequence": after_sequence,
                    "limit": limit,
                    "payloads_included": False,
                })

            task_detail_match = re.fullmatch(r"/v1/tasks/([A-Za-z0-9][A-Za-z0-9_.:@/-]{0,127})", path)
            if method == "GET" and task_detail_match:
                if self.task_runtime is None:
                    return await self._respond(send, 503, {"error": "task_runtime_unavailable"})
                try:
                    task = await asyncio.to_thread(
                        self.task_runtime.get,
                        actor_id=user.user_id,
                        task_id=task_detail_match.group(1),
                    )
                except PermissionError:
                    return await self._respond(send, 403, {"error": "task_read_forbidden"})
                except KeyError:
                    return await self._respond(send, 404, {"error": "not_found"})
                except (ValueError, RuntimeError):
                    return await self._respond(send, 503, {"error": "task_read_unavailable"})
                return await self._respond(send, 200, {
                    "task": {
                        "task_id": task.task_id,
                        "name": task.name,
                        "state": task.state,
                        "version": task.version,
                        "attempts": task.attempts,
                        "created_at": task.created_at,
                        "updated_at": task.updated_at,
                        "lease_owner": task.lease_owner,
                        "lease_expires_at": task.lease_expires_at,
                    },
                    "details_included": False,
                })

            if method == "GET" and path == "/v1/tasks":
                if self.task_runtime is None:
                    return await self._respond(send, 503, {"error": "task_runtime_unavailable"})
                try:
                    summaries = await asyncio.to_thread(
                        self.task_runtime.list_task_summaries,
                        actor_id=user.user_id,
                        limit=50,
                    )
                except PermissionError:
                    return await self._respond(send, 403, {"error": "task_listing_forbidden"})
                except (ValueError, RuntimeError):
                    return await self._respond(send, 503, {"error": "task_listing_unavailable"})
                return await self._respond(send, 200, {
                    "tasks": [asdict(item) for item in summaries],
                    "count": len(summaries),
                    "limit": 50,
                    "details_included": False,
                })

            if method == "POST" and path == "/v1/specialists/recommendations":
                if self.agent_coordinator is None:
                    return await self._respond(send, 503, {"error": "agent_coordination_unavailable"})
                payload = await self._body(receive)
                if set(payload) != {"objective", "summary", "subtasks"}:
                    return await self._respond(send, 400, {"error": "invalid_specialist_recommendation_request"})
                try:
                    draft = parse_untrusted_mission_draft(payload)
                    recommendations = await asyncio.to_thread(
                        self.agent_coordinator.recommend_specialists,
                        actor_id=user.user_id,
                        subtasks=draft.subtasks,
                    )
                except PermissionError:
                    return await self._respond(send, 403, {"error": "specialist_recommendations_forbidden"})
                except (ValueError, AgentPlanError, TypeError):
                    return await self._respond(send, 422, {"error": "specialist_recommendations_unavailable"})
                return await self._respond(send, 200, {
                    "recommendations": recommendations,
                    "requires_user_review": True,
                    "persisted": False,
                    "assignment_changed": False,
                    "dispatched": False,
                })

            if method == "POST" and path == "/v1/mission-drafts":
                if self.mission_draft_generator is None:
                    return await self._respond(send, 503, {"error": "mission_planner_unavailable"})
                if self.agent_coordinator is None:
                    return await self._respond(send, 503, {"error": "agent_coordination_unavailable"})
                payload = await self._body(receive)
                if set(payload) != {"objective"} or not isinstance(payload.get("objective"), str):
                    return await self._respond(send, 400, {"error": "invalid_mission_draft_request"})
                try:
                    draft = await asyncio.to_thread(self.mission_draft_generator, payload["objective"])
                    if not isinstance(draft, MissionDraft):
                        raise ValueError("mission planner returned an invalid draft")
                    # Re-validate the generated object at the API boundary; this
                    # endpoint only previews and never persists or dispatches it.
                    draft = parse_untrusted_mission_draft({
                        "objective": payload["objective"].strip(),
                        "summary": draft.summary,
                        "subtasks": [{
                            "subtask_id": item.subtask_id,
                            "description": item.description,
                            "required_capabilities": list(item.required_capabilities),
                            "required_permissions": list(item.required_permissions),
                            "depends_on": list(item.depends_on),
                            "requires_approval": True,
                        } for item in draft.subtasks],
                    })
                    assignments = await asyncio.to_thread(
                        self.agent_coordinator.preview_assignments,
                        actor_id=user.user_id, subtasks=draft.subtasks,
                    )
                except PermissionError:
                    return await self._respond(send, 403, {"error": "mission_planning_forbidden"})
                except (ValueError, AgentPlanError, TypeError):
                    return await self._respond(send, 422, {"error": "mission_draft_unavailable"})
                except Exception:
                    # Provider/runtime failures are deliberately opaque to callers.
                    return await self._respond(send, 503, {"error": "mission_planner_failed"})
                return await self._respond(send, 200, {
                    "draft": asdict(draft),
                    "assignments": assignments,
                    "requires_user_review": True,
                    "persisted": False,
                })

            if method == "POST" and path == "/v1/mission-proposals":
                if self.mission_proposals is None:
                    return await self._respond(send, 503, {"error": "mission_proposals_unavailable"})
                if self.agent_coordinator is None:
                    return await self._respond(send, 503, {"error": "agent_coordination_unavailable"})
                payload = await self._body(receive)
                required = {"idempotency_key", "objective", "summary", "subtasks"}
                if set(payload) != required:
                    return await self._respond(send, 400, {"error": "invalid_mission_proposal"})
                try:
                    draft = parse_untrusted_mission_draft({
                        "objective": payload["objective"],
                        "summary": payload["summary"],
                        "subtasks": payload["subtasks"],
                    })
                    parsed = draft.subtasks
                    await asyncio.to_thread(
                        self.agent_coordinator.preview_assignments,
                        actor_id=user.user_id, subtasks=parsed,
                    )
                    proposal = await asyncio.to_thread(
                        self.mission_proposals.create,
                        owner_id=user.user_id,
                        idempotency_key=payload["idempotency_key"],
                        objective=draft.objective,
                        summary=draft.summary,
                        subtasks=parsed,
                    )
                except PermissionError:
                    return await self._respond(send, 403, {"error": "mission_proposal_forbidden"})
                except WorkflowConflict:
                    return await self._respond(send, 409, {"error": "mission_proposal_conflict"})
                except (ValueError, AgentPlanError, TypeError):
                    return await self._respond(send, 400, {"error": "invalid_mission_proposal"})
                return await self._respond(send, 201, {"proposal": asdict(proposal)})

            mission_approval_match = re.fullmatch(r"/v1/mission-proposals/([a-f0-9]{32})/approve", path)
            if mission_approval_match and method == "POST":
                if self.mission_proposals is None:
                    return await self._respond(send, 503, {"error": "mission_proposals_unavailable"})
                if self.agent_coordinator is None:
                    return await self._respond(send, 503, {"error": "agent_coordination_unavailable"})
                payload = await self._body(receive)
                if (set(payload) != {"proposal_digest", "confirm"}
                        or payload.get("confirm") is not True
                        or not isinstance(payload.get("proposal_digest"), str)):
                    return await self._respond(send, 400, {"error": "explicit_confirmation_required"})
                try:
                    # Load only the authenticated owner's proposal, then refresh
                    # specialist routing and policy before recording approval.
                    current = await asyncio.to_thread(
                        self.mission_proposals.get,
                        owner_id=user.user_id,
                        proposal_id=mission_approval_match.group(1),
                    )
                    if current.proposal_digest != payload["proposal_digest"]:
                        raise WorkflowConflict("proposal digest changed")
                    await asyncio.to_thread(
                        self.agent_coordinator.preview_assignments,
                        actor_id=user.user_id, subtasks=current.subtasks,
                    )
                    approved = await asyncio.to_thread(
                        self.mission_proposals.approve,
                        owner_id=user.user_id,
                        proposal_id=current.proposal_id,
                        expected_digest=payload["proposal_digest"],
                    )
                except PermissionError:
                    return await self._respond(send, 403, {"error": "mission_approval_forbidden"})
                except KeyError:
                    return await self._respond(send, 404, {"error": "not_found"})
                except WorkflowConflict:
                    return await self._respond(send, 409, {"error": "mission_proposal_conflict"})
                except AgentPlanError:
                    return await self._respond(send, 409, {"error": "mission_capabilities_changed"})
                except (ValueError, TypeError):
                    return await self._respond(send, 400, {"error": "invalid_mission_approval"})
                return await self._respond(send, 200, {
                    "proposal": asdict(approved),
                    "plan_materialization_pending": True,
                    "dispatched": False,
                })

            mission_materialize_match = re.fullmatch(r"/v1/mission-proposals/([a-f0-9]{32})/materialize", path)
            if mission_materialize_match and method == "POST":
                if self.mission_materializer is None:
                    return await self._respond(send, 503, {"error": "mission_materializer_unavailable"})
                payload = await self._body(receive)
                if (set(payload) != {"proposal_digest", "confirm"}
                        or payload.get("confirm") is not True
                        or not isinstance(payload.get("proposal_digest"), str)):
                    return await self._respond(send, 400, {"error": "explicit_confirmation_required"})
                try:
                    result = await asyncio.to_thread(
                        self.mission_materializer.materialize,
                        actor_id=user.user_id,
                        proposal_id=mission_materialize_match.group(1),
                        expected_digest=payload["proposal_digest"],
                    )
                except PermissionError:
                    return await self._respond(send, 403, {"error": "mission_materialization_forbidden"})
                except KeyError:
                    return await self._respond(send, 404, {"error": "not_found"})
                except WorkflowConflict:
                    return await self._respond(send, 409, {"error": "mission_materialization_conflict"})
                except AgentPlanError:
                    return await self._respond(send, 409, {"error": "mission_capabilities_changed"})
                except (ValueError, TypeError):
                    return await self._respond(send, 400, {"error": "invalid_mission_materialization"})
                return await self._respond(send, 200, {
                    "proposal": asdict(result.proposal),
                    "plan": asdict(result.plan),
                    "recovered_or_replayed": result.recovered_or_replayed,
                    "dispatched": False,
                })

            mission_proposal_match = re.fullmatch(r"/v1/mission-proposals/([a-f0-9]{32})", path)
            if mission_proposal_match and method == "GET":
                if self.mission_proposals is None:
                    return await self._respond(send, 503, {"error": "mission_proposals_unavailable"})
                try:
                    proposal = await asyncio.to_thread(
                        self.mission_proposals.get,
                        owner_id=user.user_id,
                        proposal_id=mission_proposal_match.group(1),
                    )
                except PermissionError:
                    return await self._respond(send, 403, {"error": "mission_proposal_forbidden"})
                except KeyError:
                    return await self._respond(send, 404, {"error": "not_found"})
                return await self._respond(send, 200, {"proposal": asdict(proposal)})

            if method == "GET" and path == "/v1/mission-proposals":
                if self.mission_proposals is None:
                    return await self._respond(send, 503, {"error": "mission_proposals_unavailable"})
                try:
                    proposals = await asyncio.to_thread(
                        self.mission_proposals.list_for_owner,
                        owner_id=user.user_id, limit=25,
                    )
                except PermissionError:
                    return await self._respond(send, 403, {"error": "mission_proposal_forbidden"})
                return await self._respond(send, 200, {"proposals": [asdict(item) for item in proposals]})

            if method == "GET" and path == "/v1/agent-plans":
                if self.agent_coordinator is None:
                    return await self._respond(send, 503, {"error": "agent_coordination_unavailable"})
                try:
                    plans = await asyncio.to_thread(
                        self.agent_coordinator.list_plans,
                        actor_id=user.user_id, limit=25,
                    )
                except PermissionError:
                    return await self._respond(send, 403, {"error": "agent_plan_forbidden"})
                return await self._respond(send, 200, {"plans": [asdict(plan) for plan in plans]})

            agent_plan_reviewers_match = re.fullmatch(
                r"/v1/agent-plans/([A-Za-z0-9-]{16,64})/reviewers", path,
            )
            if agent_plan_reviewers_match and method == "GET":
                if self.agent_coordinator is None:
                    return await self._respond(send, 503, {"error": "agent_coordination_unavailable"})
                try:
                    recommendations = await asyncio.to_thread(
                        self.agent_coordinator.recommend_independent_reviewers,
                        actor_id=user.user_id,
                        plan_id=agent_plan_reviewers_match.group(1),
                    )
                except PermissionError:
                    return await self._respond(send, 403, {"error": "agent_plan_review_forbidden"})
                except KeyError:
                    return await self._respond(send, 404, {"error": "agent_plan_not_found"})
                except ValueError:
                    return await self._respond(send, 400, {"error": "invalid_reviewer_request"})
                return await self._respond(send, 200, {
                    "reviewers": recommendations,
                    "read_only": True,
                    "review_tasks_created": False,
                    "assignment_changed": False,
                    "dispatched": False,
                })

            independent_review_reconcile_match = re.fullmatch(
                r"/v1/independent-reviews/([a-f0-9]{32})/reconcile", path,
            )
            if independent_review_reconcile_match and method == "POST":
                if self.independent_review_reconciler is None:
                    return await self._respond(send, 503, {"error": "independent_review_reconciliation_unavailable"})
                payload = await self._body(receive)
                if payload != {"confirm": True}:
                    return await self._respond(send, 400, {"error": "explicit_confirmation_required"})
                try:
                    result = await asyncio.to_thread(
                        self.independent_review_reconciler.reconcile,
                        actor_id=user.user_id,
                        review_id=independent_review_reconcile_match.group(1),
                    )
                except PermissionError:
                    return await self._respond(send, 403, {"error": "independent_review_reconcile_forbidden"})
                except KeyError:
                    return await self._respond(send, 404, {"error": "independent_review_not_found"})
                except AgentPlanError:
                    return await self._respond(send, 409, {"error": "independent_review_state_conflict"})
                except (ValueError, TypeError):
                    return await self._respond(send, 400, {"error": "invalid_independent_review_reconciliation"})
                return await self._respond(send, 200, {
                    "reconciliation": result,
                    "reconciled": True,
                    "dispatched": False,
                    "retried": False,
                })

            successor_create_path = "/v1/independent-reviews/successors"
            if method == "POST" and path == successor_create_path:
                if self.review_successor_store is None:
                    return await self._respond(send, 503, {"error": "successor_review_unavailable"})
                payload = await self._body(receive)
                if set(payload) != {"supersedes_review_id", "reviewer_agent_id", "evidence_refs", "idempotency_key", "confirm"}:
                    return await self._respond(send, 400, {"error": "invalid_successor_review_request"})
                if payload.get("confirm") is not True:
                    return await self._respond(send, 400, {"error": "explicit_confirmation_required"})
                try:
                    proposal = await asyncio.to_thread(
                        self.review_successor_store.create,
                        owner_id=user.user_id,
                        supersedes_review_id=payload["supersedes_review_id"],
                        reviewer_agent_id=payload["reviewer_agent_id"],
                        evidence_refs=payload["evidence_refs"],
                        idempotency_key=payload["idempotency_key"],
                        confirm=True,
                    )
                except PermissionError:
                    return await self._respond(send, 403, {"error": "successor_review_forbidden"})
                except KeyError:
                    return await self._respond(send, 404, {"error": "successor_predecessor_not_found"})
                except ReviewSuccessorConflict:
                    return await self._respond(send, 409, {"error": "successor_review_state_conflict"})
                except (ValueError, TypeError):
                    return await self._respond(send, 400, {"error": "invalid_successor_review_request"})
                return await self._respond(send, 201, {
                    "proposal": self._successor_proposal_projection(proposal),
                    "task_created": False,
                    "dispatched": False,
                })

            successor_get_match = re.fullmatch(
                r"/v1/independent-reviews/successors/([a-f0-9]{32})", path,
            )
            if successor_get_match and method == "GET":
                if self.review_successor_store is None:
                    return await self._respond(send, 503, {"error": "successor_review_unavailable"})
                try:
                    proposal = await asyncio.to_thread(
                        self.review_successor_store.get,
                        owner_id=user.user_id,
                        successor_review_id=successor_get_match.group(1),
                    )
                except PermissionError:
                    return await self._respond(send, 403, {"error": "successor_review_forbidden"})
                except KeyError:
                    return await self._respond(send, 404, {"error": "successor_review_not_found"})
                except ValueError:
                    return await self._respond(send, 400, {"error": "invalid_successor_review_id"})
                return await self._respond(send, 200, {
                    "proposal": self._successor_proposal_projection(proposal),
                })

            successor_approve_match = re.fullmatch(
                r"/v1/independent-reviews/successors/([a-f0-9]{32})/approve", path,
            )
            if successor_approve_match and method == "POST":
                if self.review_successor_store is None:
                    return await self._respond(send, 503, {"error": "successor_review_unavailable"})
                payload = await self._body(receive)
                if set(payload) != {"expected_digest", "expected_version", "confirm"}:
                    return await self._respond(send, 400, {"error": "invalid_successor_approval_request"})
                if payload.get("confirm") is not True:
                    return await self._respond(send, 400, {"error": "explicit_confirmation_required"})
                try:
                    proposal = await asyncio.to_thread(
                        self.review_successor_store.approve,
                        owner_id=user.user_id,
                        successor_review_id=successor_approve_match.group(1),
                        expected_digest=payload["expected_digest"],
                        expected_version=payload["expected_version"],
                        confirm=True,
                    )
                except PermissionError:
                    return await self._respond(send, 403, {"error": "successor_review_forbidden"})
                except KeyError:
                    return await self._respond(send, 404, {"error": "successor_review_not_found"})
                except ReviewSuccessorConflict:
                    return await self._respond(send, 409, {"error": "successor_review_state_conflict"})
                except (ValueError, TypeError):
                    return await self._respond(send, 400, {"error": "invalid_successor_approval_request"})
                return await self._respond(send, 200, {
                    "proposal": self._successor_proposal_projection(proposal),
                    "task_created": False,
                    "dispatched": False,
                })

            successor_materialize_match = re.fullmatch(
                r"/v1/independent-reviews/successors/([a-f0-9]{32})/materialize", path,
            )
            if successor_materialize_match and method == "POST":
                if self.successor_review_materializer is None:
                    return await self._respond(send, 503, {"error": "successor_review_unavailable"})
                payload = await self._body(receive)
                if payload != {"confirm": True}:
                    return await self._respond(send, 400, {"error": "explicit_confirmation_required"})
                try:
                    task = await asyncio.to_thread(
                        self.successor_review_materializer.materialize,
                        owner_id=user.user_id,
                        successor_review_id=successor_materialize_match.group(1),
                    )
                except SuccessorReviewMaterializationDenied:
                    return await self._respond(send, 409, {"error": "successor_review_not_materializable"})
                except PermissionError:
                    return await self._respond(send, 403, {"error": "successor_review_materialization_forbidden"})
                except KeyError:
                    return await self._respond(send, 404, {"error": "successor_review_not_found"})
                except (ValueError, TypeError):
                    return await self._respond(send, 400, {"error": "invalid_successor_materialization_request"})
                return await self._respond(send, 201, {
                    "task": {
                        "task_id": task.task_id,
                        "state": task.state,
                        "version": task.version,
                        "requires_approval": True,
                    },
                    "dispatched": False,
                    "decision_recorded": False,
                })

            successor_reconcile_match = re.fullmatch(
                r"/v1/independent-reviews/successors/([a-f0-9]{32})/reconcile", path,
            )
            if successor_reconcile_match and method == "POST":
                if self.successor_review_reconciler is None:
                    return await self._respond(send, 503, {"error": "successor_review_reconciliation_unavailable"})
                payload = await self._body(receive)
                if payload != {"confirm": True}:
                    return await self._respond(send, 400, {"error": "explicit_confirmation_required"})
                try:
                    result = await asyncio.to_thread(
                        self.successor_review_reconciler.reconcile,
                        actor_id=user.user_id,
                        successor_review_id=successor_reconcile_match.group(1),
                        confirm=True,
                    )
                except PermissionError:
                    return await self._respond(send, 403, {"error": "successor_review_reconciliation_forbidden"})
                except KeyError:
                    return await self._respond(send, 404, {"error": "successor_review_not_found"})
                except AgentPlanError:
                    return await self._respond(send, 409, {"error": "successor_review_state_conflict"})
                except SuccessorReviewReconciliationConflict:
                    return await self._respond(send, 409, {"error": "successor_evidence_not_verified"})
                except (ValueError, TypeError):
                    return await self._respond(send, 400, {"error": "invalid_successor_review_reconciliation"})
                return await self._respond(send, 200, {"reconciliation": result})

            agent_plan_reconcile_match = re.fullmatch(
                r"/v1/agent-plans/([A-Za-z0-9-]{16,64})/reconcile", path,
            )
            if agent_plan_reconcile_match and method == "POST":
                if self.agent_coordinator is None:
                    return await self._respond(send, 503, {"error": "agent_coordination_unavailable"})
                payload = await self._body(receive)
                if payload != {"confirm": True}:
                    return await self._respond(send, 400, {"error": "explicit_confirmation_required"})
                try:
                    plan = await asyncio.to_thread(
                        self.agent_coordinator.reconcile_plan,
                        actor_id=user.user_id,
                        plan_id=agent_plan_reconcile_match.group(1),
                    )
                except PermissionError:
                    return await self._respond(send, 403, {"error": "agent_plan_reconcile_forbidden"})
                except KeyError:
                    return await self._respond(send, 404, {"error": "agent_plan_not_found"})
                except WorkflowConflict:
                    return await self._respond(send, 409, {"error": "agent_plan_state_conflict"})
                except ValueError:
                    return await self._respond(send, 400, {"error": "invalid_reconciliation_request"})
                return await self._respond(send, 200, {
                    "plan": asdict(plan),
                    "reconciled": True,
                    "dispatched": False,
                    "retried": False,
                })

            task_approval_match = re.fullmatch(
                r"/v1/agent-plans/([A-Za-z0-9-]{16,64})/subtasks/([A-Za-z0-9_.-]{1,100})/approve",
                path,
            )
            if task_approval_match and method == "POST":
                if self.agent_coordinator is None:
                    return await self._respond(send, 503, {"error": "agent_coordination_unavailable"})
                payload = await self._body(receive)
                if set(payload) != {"confirm", "expected_version"} or payload.get("confirm") is not True:
                    return await self._respond(send, 400, {"error": "explicit_confirmation_required"})
                expected_version = payload.get("expected_version")
                if type(expected_version) is not int or expected_version < 0:
                    return await self._respond(send, 400, {"error": "invalid_expected_version"})
                plan_id, subtask_id = task_approval_match.groups()
                try:
                    plan = await asyncio.to_thread(
                        self.agent_coordinator.get_plan,
                        actor_id=user.user_id, plan_id=plan_id,
                    )
                    subtask = next((item for item in plan.subtasks if item.subtask_id == subtask_id), None)
                    if subtask is None:
                        return await self._respond(send, 404, {"error": "agent_subtask_not_found"})
                    if not subtask.task_id or not subtask.requires_approval:
                        return await self._respond(send, 409, {"error": "task_not_approval_pending"})
                    task = await asyncio.to_thread(
                        self.agent_coordinator.runtime.get,
                        actor_id=user.user_id, task_id=subtask.task_id,
                    )
                    if task.state != "queued" or not any(
                        isinstance(step, dict) and step.get("requires_approval") is True
                        for step in task.steps
                    ):
                        return await self._respond(send, 409, {"error": "task_not_approval_pending"})
                    approved = await asyncio.to_thread(
                        self.agent_coordinator.runtime.approve,
                        actor_id=user.user_id, task_id=subtask.task_id,
                        session_id=session_id, expected_version=expected_version,
                    )
                    refreshed = await asyncio.to_thread(
                        self.agent_coordinator.get_plan,
                        actor_id=user.user_id, plan_id=plan_id,
                    )
                except PermissionError:
                    return await self._respond(send, 403, {"error": "task_approval_forbidden"})
                except KeyError:
                    return await self._respond(send, 404, {"error": "agent_plan_not_found"})
                except (WorkflowConflict, WorkflowTransitionError):
                    return await self._respond(send, 409, {"error": "task_version_conflict"})
                except ValueError:
                    return await self._respond(send, 400, {"error": "invalid_task_approval"})
                approved_subtask = next(
                    item for item in refreshed.subtasks
                    if item.subtask_id == subtask_id
                )
                return await self._respond(send, 200, {
                    "task": {
                        "task_id": approved.task_id,
                        "state": approved.state,
                        "version": approved.version,
                        "attempts": approved.attempts,
                        "updated_at": approved.updated_at,
                    },
                    "subtask": {
                        "subtask_id": approved_subtask.subtask_id,
                        "agent_id": approved_subtask.agent_id,
                        "status": approved_subtask.status,
                        "task_id": approved_subtask.task_id,
                    },
                    "approved": True,
                    "session_bound": True,
                    "dispatched": False,
                })

            agent_plan_execute_match = re.fullmatch(r"/v1/agent-plans/([A-Za-z0-9-]{16,64})/execute", path)
            if agent_plan_execute_match and method == "POST":
                if self.delegation_loop is None:
                    return await self._respond(send, 503, {"error": "delegation_execution_unavailable"})
                payload = await self._body(receive)
                if payload != {"confirm": True}:
                    return await self._respond(send, 400, {"error": "explicit_confirmation_required"})
                try:
                    result = await asyncio.to_thread(
                        self.delegation_loop.run,
                        actor_id=user.user_id,
                        plan_id=agent_plan_execute_match.group(1),
                    )
                except PermissionError:
                    return await self._respond(send, 403, {"error": "agent_dispatch_forbidden"})
                except KeyError:
                    return await self._respond(send, 404, {"error": "agent_plan_not_found"})
                except ValueError:
                    return await self._respond(send, 400, {"error": "invalid_execution_request"})
                except WorkflowConflict:
                    return await self._respond(send, 409, {"error": "agent_plan_state_conflict"})
                return await self._respond(send, 200, {
                    "plan": asdict(result.plan),
                    "iterations": result.iterations,
                    "tasks_completed_this_run": result.tasks_completed_this_run,
                    "stop_reason": result.stop_reason,
                    "execution_requested": True,
                    "completed": False,
                })

            agent_plan_retry_match = re.fullmatch(
                r"/v1/agent-plans/([A-Za-z0-9-]{16,64})/subtasks/([A-Za-z0-9_.-]{1,100})/retry",
                path,
            )
            if agent_plan_retry_match and method == "POST":
                if self.agent_coordinator is None:
                    return await self._respond(send, 503, {"error": "agent_coordination_unavailable"})
                payload = await self._body(receive)
                if set(payload) != {"confirm", "expected_version"} or payload.get("confirm") is not True:
                    return await self._respond(send, 400, {"error": "explicit_confirmation_required"})
                expected_version = payload.get("expected_version")
                if type(expected_version) is not int or expected_version < 0:
                    return await self._respond(send, 400, {"error": "invalid_task_version"})
                try:
                    plan = await asyncio.to_thread(
                        self.agent_coordinator.retry_subtask,
                        actor_id=user.user_id,
                        plan_id=agent_plan_retry_match.group(1),
                        subtask_id=agent_plan_retry_match.group(2),
                        expected_version=expected_version,
                    )
                except PermissionError:
                    return await self._respond(send, 403, {"error": "agent_retry_forbidden"})
                except KeyError:
                    return await self._respond(send, 404, {"error": "agent_plan_or_subtask_not_found"})
                except WorkflowConflict:
                    return await self._respond(send, 409, {"error": "task_version_conflict"})
                except WorkflowTransitionError:
                    return await self._respond(send, 409, {"error": "task_not_retryable"})
                except ValueError:
                    return await self._respond(send, 400, {"error": "invalid_retry_request"})
                retried_subtask = next(
                    item for item in plan.subtasks
                    if item.subtask_id == agent_plan_retry_match.group(2)
                )
                return await self._respond(send, 200, {
                    "plan": asdict(plan),
                    "task_id": retried_subtask.task_id,
                    "state": retried_subtask.status,
                    "retried": True,
                    "dispatched": False,
                })

            agent_plan_cancel_match = re.fullmatch(r"/v1/agent-plans/([A-Za-z0-9-]{16,64})/cancel", path)
            if agent_plan_cancel_match and method == "POST":
                if self.agent_coordinator is None:
                    return await self._respond(send, 503, {"error": "agent_coordination_unavailable"})
                payload = await self._body(receive)
                if set(payload) != {"confirm"} or payload.get("confirm") is not True:
                    return await self._respond(send, 400, {"error": "explicit_confirmation_required"})
                try:
                    plan = await asyncio.to_thread(
                        self.agent_coordinator.cancel_plan,
                        actor_id=user.user_id, plan_id=agent_plan_cancel_match.group(1),
                    )
                except PermissionError:
                    return await self._respond(send, 403, {"error": "agent_plan_cancel_forbidden"})
                except KeyError:
                    return await self._respond(send, 404, {"error": "agent_plan_not_found"})
                except WorkflowConflict:
                    return await self._respond(send, 409, {"error": "agent_plan_state_conflict"})
                return await self._respond(send, 200, {
                    "plan": asdict(plan),
                    "cancelled": all(item.status in {"succeeded", "failed", "cancelled", "blocked"} for item in plan.subtasks),
                    "dispatched": False,
                })

            agent_plan_overview_match = re.fullmatch(r"/v1/agent-plans/overview", path)
            if agent_plan_overview_match and method == "GET":
                if self.agent_coordinator is None:
                    return await self._respond(send, 503, {"error": "agent_coordination_unavailable"})
                try:
                    overview = await asyncio.to_thread(
                        self.agent_coordinator.executive_overview,
                        actor_id=user.user_id,
                        limit=25,
                    )
                except PermissionError:
                    return await self._respond(send, 403, {"error": "agent_plan_overview_forbidden"})
                except ValueError:
                    return await self._respond(send, 400, {"error": "invalid_overview_request"})
                overview["plans"] = list(overview["plans"])
                overview["attention"] = list(overview["attention"])
                return await self._respond(send, 200, overview)

            if method == "GET" and path == "/v1/specialists/operations":
                if self.agent_coordinator is None:
                    return await self._respond(send, 503, {"error": "agent_coordination_unavailable"})
                try:
                    report = await asyncio.to_thread(
                        self.agent_coordinator.specialist_operations,
                        actor_id=user.user_id,
                        plan_limit=50,
                    )
                except PermissionError:
                    return await self._respond(send, 403, {"error": "specialist_operations_forbidden"})
                except ValueError:
                    return await self._respond(send, 400, {"error": "invalid_specialist_operations_request"})
                report["specialists"] = list(report["specialists"])
                return await self._respond(send, 200, report)

            agent_plan_diagnostics_match = re.fullmatch(
                r"/v1/agent-plans/([A-Za-z0-9-]{16,64})/diagnostics", path,
            )
            if agent_plan_diagnostics_match and method == "GET":
                if self.agent_coordinator is None:
                    return await self._respond(send, 503, {"error": "agent_coordination_unavailable"})
                try:
                    diagnosis = await asyncio.to_thread(
                        self.agent_coordinator.diagnose_plan,
                        actor_id=user.user_id,
                        plan_id=agent_plan_diagnostics_match.group(1),
                    )
                except PermissionError:
                    return await self._respond(send, 403, {"error": "agent_plan_diagnostics_forbidden"})
                except KeyError:
                    return await self._respond(send, 404, {"error": "agent_plan_not_found"})
                except ValueError:
                    return await self._respond(send, 400, {"error": "invalid_diagnostics_request"})
                diagnosis["diagnoses"] = list(diagnosis["diagnoses"])
                return await self._respond(send, 200, diagnosis)

            agent_plan_timeline_match = re.fullmatch(
                r"/v1/agent-plans/([A-Za-z0-9-]{16,64})/timeline", path,
            )
            if agent_plan_timeline_match and method == "GET":
                if self.agent_coordinator is None:
                    return await self._respond(send, 503, {"error": "agent_coordination_unavailable"})
                try:
                    events = await asyncio.to_thread(
                        self.agent_coordinator.mission_timeline,
                        actor_id=user.user_id,
                        plan_id=agent_plan_timeline_match.group(1),
                        limit=100,
                    )
                except PermissionError:
                    return await self._respond(send, 403, {"error": "agent_plan_timeline_forbidden"})
                except KeyError:
                    return await self._respond(send, 404, {"error": "agent_plan_not_found"})
                except ValueError:
                    return await self._respond(send, 400, {"error": "invalid_timeline_request"})
                return await self._respond(send, 200, {
                    "events": list(events), "limit": 100,
                    "dispatched": False,
                })

            agent_plan_match = re.fullmatch(r"/v1/agent-plans/([A-Za-z0-9-]{16,64})", path)
            if agent_plan_match and method == "GET":
                if self.agent_coordinator is None:
                    return await self._respond(send, 503, {"error": "agent_coordination_unavailable"})
                try:
                    plan = await asyncio.to_thread(
                        self.agent_coordinator.get_plan,
                        actor_id=user.user_id, plan_id=agent_plan_match.group(1),
                    )
                except PermissionError:
                    return await self._respond(send, 403, {"error": "agent_plan_forbidden"})
                except KeyError:
                    return await self._respond(send, 404, {"error": "agent_plan_not_found"})
                return await self._respond(send, 200, {"plan": asdict(plan)})

            if method == "GET" and path == "/v1/auth/me":
                return await self._respond(send, 200, {
                    "user": {"user_id": user.user_id, "username": user.username, "role": user.role}
                })

            if method == "PUT" and path == "/v1/providers/active":
                if user.role != "admin":
                    return await self._respond(send, 403, {"error": "administrator_required"})
                if self.provider_selector is None:
                    return await self._respond(send, 503, {"error": "provider_selection_unavailable"})
                payload = await self._body(receive)
                if (set(payload) != {"provider", "confirm_global", "confirm_cloud"}
                        or not isinstance(payload.get("provider"), str)
                        or payload.get("confirm_global") is not True
                        or not isinstance(payload.get("confirm_cloud"), bool)):
                    return await self._respond(send, 400, {"error": "explicit_confirmation_required"})
                try:
                    target = next(
                        (item for item in self.provider_catalog()
                         if item.get("name") == payload["provider"].strip().lower()),
                        None,
                    )
                    if target is None:
                        return await self._respond(send, 422, {"error": "provider_not_implemented"})
                    if target.get("privacy") != "local_runtime" and not payload["confirm_cloud"]:
                        return await self._respond(send, 400, {"error": "cloud_consent_required"})
                    selected = self.provider_selector(payload["provider"])
                except ValueError as exc:
                    code = str(exc)
                    if code not in {"invalid_provider", "provider_not_implemented", "provider_not_ready"}:
                        code = "provider_selection_rejected"
                    return await self._respond(send, 422, {"error": code})
                except Exception:
                    return await self._respond(send, 503, {"error": "provider_selection_failed"})
                return await self._respond(send, 200, {"provider": {
                    key: selected[key] for key in (
                        "name", "label", "implemented", "ready", "privacy",
                        "configured_model", "credential_configured", "selected", "status",
                    ) if key in selected
                }})

            if method == "GET" and path == "/v1/providers":
                try:
                    providers = self.provider_catalog()
                    if not isinstance(providers, list) or len(providers) > 32:
                        raise ValueError("invalid provider catalog")
                    safe = []
                    for item in providers:
                        if not isinstance(item, dict):
                            raise ValueError("invalid provider catalog entry")
                        safe.append({
                            key: item[key] for key in (
                                "name", "label", "implemented", "ready", "privacy",
                                "configured_model", "credential_configured", "selected", "status",
                            ) if key in item
                        })
                    return await self._respond(send, 200, {"providers": safe})
                except Exception:
                    return await self._respond(send, 500, {"error": "provider_catalog_unavailable"})

            if method == "GET" and path == "/v1/conversations":
                items = await asyncio.to_thread(
                    self.conversations.list, owner_id=user.user_id, limit=50
                )
                return await self._respond(send, 200, {"conversations": items})

            if method == "POST" and path == "/v1/conversations":
                payload = await self._body(receive)
                if set(payload) - {"title"}:
                    return await self._respond(send, 400, {"error": "invalid_request"})
                conversation = await asyncio.to_thread(
                    self.conversations.create,
                    owner_id=user.user_id,
                    title=payload.get("title", "New conversation"),
                )
                return await self._respond(send, 201, conversation)


            cancel_match = re.fullmatch(r"/v1/conversations/([^/]+)/messages/cancel", path)
            if cancel_match and method == "POST":
                conversation_id = cancel_match.group(1)
                if not _CONVERSATION_ID.fullmatch(conversation_id):
                    return await self._respond(send, 404, {"error": "not_found"})
                payload = await self._body(receive)
                if set(payload) != {"request_id"} or not isinstance(payload.get("request_id"), str) or not payload["request_id"].strip() or len(payload["request_id"]) > 160:
                    return await self._respond(send, 400, {"error": "invalid_request"})
                # Ownership is checked before cancellation; callers cannot cancel
                # another user's generation by guessing a conversation or request ID.
                await asyncio.to_thread(
                    self.conversations.store.get_conversation,
                    owner_id=user.user_id, conversation_id=conversation_id,
                )
                key = (user.user_id, conversation_id, payload["request_id"])
                with self._active_lock:
                    cancellation = self._active_generations.get(key)
                    if cancellation is not None:
                        cancellation.set()
                return await self._respond(send, 200, {"cancel_requested": cancellation is not None})

            match = re.fullmatch(r"/v1/conversations/([^/]+)/messages", path)
            if match and not _CONVERSATION_ID.fullmatch(match.group(1)):
                return await self._respond(send, 404, {"error": "not_found"})

            stream_match = re.fullmatch(r"/v1/conversations/([^/]+)/messages/stream", path)
            if stream_match and method == "POST":
                conversation_id = stream_match.group(1)
                if not _CONVERSATION_ID.fullmatch(conversation_id):
                    return await self._respond(send, 404, {"error": "not_found"})
                payload = await self._body(receive)
                required = {"content", "request_id", "expected_version"}
                if set(payload) != required or not isinstance(payload.get("content"), str) or not isinstance(payload.get("request_id"), str) or type(payload.get("expected_version")) is not int:
                    return await self._respond(send, 400, {"error": "invalid_request"})
                tools = self.tools_for_user(user)
                if not isinstance(tools, list) or len(tools) > 32:
                    return await self._respond(send, 500, {"error": "tool_configuration_error"})
                return await self._stream_reply(
                    send, receive=receive, owner_id=user.user_id, conversation_id=conversation_id,
                    payload=payload, tools=tools,
                )

            if match and method == "GET":
                query = self._query(scope)
                after = query.get("after_sequence")
                try:
                    after_sequence = int(after) if after is not None else None
                except (TypeError, ValueError):
                    return await self._respond(send, 400, {"error": "invalid_pagination"})
                messages = await asyncio.to_thread(
                    self.conversations.history,
                    owner_id=user.user_id,
                    conversation_id=match.group(1),
                    limit=100,
                    after_sequence=after_sequence,
                )
                return await self._respond(send, 200, {"messages": messages})

            if match and method == "POST":
                payload = await self._body(receive)
                required = {"content", "request_id", "expected_version"}
                if set(payload) != required:
                    return await self._respond(send, 400, {"error": "invalid_request"})
                if not isinstance(payload["content"], str) or not isinstance(payload["request_id"], str):
                    return await self._respond(send, 400, {"error": "invalid_request"})
                if type(payload["expected_version"]) is not int:
                    return await self._respond(send, 400, {"error": "invalid_request"})
                tools = self.tools_for_user(user)
                if not isinstance(tools, list) or len(tools) > 32:
                    return await self._respond(send, 500, {"error": "tool_configuration_error"})
                result = await asyncio.to_thread(
                    self.conversations.reply,
                    owner_id=user.user_id,
                    conversation_id=match.group(1),
                    user_text=payload["content"],
                    request_id=payload["request_id"],
                    expected_version=payload["expected_version"],
                    tools=tools,
                )
                return await self._respond(send, 200, result)

            return await self._respond(send, 404, {"error": "not_found"})
        except ConversationNotFound:
            return await self._respond(send, 404, {"error": "not_found"})
        except ConversationConflict:
            return await self._respond(send, 409, {"error": "conversation_conflict"})
        except (ValueError, ConversationError):
            return await self._respond(send, 400, {"error": "invalid_request"})
        except Exception:
            # Never leak credentials, provider output, SQL, or internal traces.
            return await self._respond(send, 500, {"error": "internal_error"})

    def _list_learning_proposals(self):
        """Return bounded proposal summaries without raw experience records."""
        pending = self.improvement_proposals.list_proposals(status="proposed", limit=100)
        dismissed = self.improvement_proposals.list_proposals(status="dismissed", limit=100)
        return [asdict(item) for item in pending + dismissed]

    async def _stream_reply(self, send, *, receive, owner_id, conversation_id, payload, tools):
        """Run synchronous generation off-loop and emit bounded SSE events."""
        loop = asyncio.get_running_loop()
        events = asyncio.Queue(maxsize=64)
        cancellation = threading.Event()
        active_key = (owner_id, conversation_id, payload["request_id"])
        with self._active_lock:
            if active_key in self._active_generations:
                return await self._respond(send, 409, {"error": "generation_already_active"})
            self._active_generations[active_key] = cancellation
        sentinel = object()

        def publish(event):
            def enqueue():
                if events.full():
                    # A slow client must not stall provider generation forever.
                    while not events.empty():
                        try:
                            events.get_nowait()
                        except asyncio.QueueEmpty:
                            break
                    events.put_nowait({"type": "error", "error": "stream_consumer_too_slow"})
                else:
                    events.put_nowait(event)
            loop.call_soon_threadsafe(enqueue)

        def run():
            try:
                result = self.conversations.reply(
                    owner_id=owner_id,
                    conversation_id=conversation_id,
                    user_text=payload["content"],
                    request_id=payload["request_id"],
                    expected_version=payload["expected_version"],
                    tools=tools,
                    on_text_delta=lambda text: publish({"type": "delta", "text": text}),
                    cancellation_requested=cancellation.is_set,
                )
                publish({"type": "cancelled" if result.get("status") == "cancelled" else "completed", "result": result})
            except ConversationNotFound:
                publish({"type": "error", "error": "not_found"})
            except ConversationConflict:
                publish({"type": "error", "error": "conversation_conflict"})
            except Exception:
                publish({"type": "error", "error": "internal_error"})
            finally:
                with self._active_lock:
                    self._active_generations.pop(active_key, None)
                loop.call_soon_threadsafe(events.put_nowait, sentinel)

        await send({
            "type": "http.response.start",
            "status": 200,
            "headers": [
                (b"content-type", b"text/event-stream; charset=utf-8"),
                (b"cache-control", b"no-cache, no-store"),
                (b"x-content-type-options", b"nosniff"),
                (b"x-accel-buffering", b"no"),
            ],
        })
        worker = asyncio.create_task(asyncio.to_thread(run))
        async def watch_disconnect():
            while True:
                incoming = await receive()
                if incoming.get("type") == "http.disconnect":
                    cancellation.set()
                    return
        disconnect_watcher = asyncio.create_task(watch_disconnect())
        try:
            while True:
                event = await events.get()
                if event is sentinel:
                    break
                frame = ("event: " + event["type"] + "\n" +
                         "data: " + json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n\n")
                await send({"type": "http.response.body", "body": frame.encode("utf-8"), "more_body": True})
            await worker
            await send({"type": "http.response.body", "body": b"", "more_body": False})
        except Exception:
            cancellation.set()
            # A disconnected client must not turn the worker into an unobserved task.
            await worker
            raise
        finally:
            disconnect_watcher.cancel()
            try:
                await disconnect_watcher
            except asyncio.CancelledError:
                pass

    @staticmethod
    def _successor_proposal_projection(proposal) -> dict[str, Any]:
        """Return owner-actionable metadata without exposing evidence references."""
        return {
            "successor_review_id": proposal.successor_review_id,
            "plan_id": proposal.plan_id,
            "subtask_id": proposal.subtask_id,
            "reviewer_agent_id": proposal.reviewer_agent_id,
            "manifest_digest": proposal.manifest_digest,
            "supersedes_review_id": proposal.supersedes_review_id,
            "status": proposal.status,
            "version": proposal.version,
            "approved_at": proposal.approved_at,
        }

    async def _principal(self, scope):
        headers = {
            key.lower(): value for key, value in scope.get("headers", [])
            if isinstance(key, bytes) and isinstance(value, bytes)
        }
        authorization = headers.get(b"authorization", b"").decode("latin-1")
        scheme, separator, token = authorization.partition(" ")
        if not separator or scheme.lower() != "bearer" or not token or len(token) > 256:
            return None, None
        user = await asyncio.to_thread(self.auth.resolve_session, token)
        return user, token if user is not None else None

    @staticmethod
    async def _body(receive):
        chunks = bytearray()
        while True:
            event = await receive()
            if event["type"] == "http.disconnect":
                raise ValueError("client disconnected")
            if event["type"] != "http.request":
                continue
            chunks.extend(event.get("body", b""))
            if len(chunks) > _MAX_BODY_BYTES:
                raise ValueError("request body too large")
            if not event.get("more_body", False):
                break
        try:
            value = json.loads(chunks.decode("utf-8") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ValueError("invalid JSON") from None
        if not isinstance(value, dict):
            raise ValueError("JSON body must be an object")
        return value

    @staticmethod
    def _query(scope):
        from urllib.parse import parse_qs
        raw = scope.get("query_string", b"").decode("ascii", "ignore")
        parsed = parse_qs(raw, keep_blank_values=False, max_num_fields=8)
        return {key: values[-1] for key, values in parsed.items() if values}

    @staticmethod
    async def _respond(send, status, payload, *, extra_headers=None):
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        headers = [
            (b"content-type", b"application/json; charset=utf-8"),
            (b"content-length", str(len(body)).encode("ascii")),
            (b"cache-control", b"no-store"),
            (b"x-content-type-options", b"nosniff"),
        ]
        if extra_headers:
            headers.extend(extra_headers)
        await send({
            "type": "http.response.start",
            "status": status,
            "headers": headers,
        })
        await send({"type": "http.response.body", "body": body})
