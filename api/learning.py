"""Authenticated, owner-scoped HTTP API for consent-aware learning signals.

The API accepts only bounded structured feedback. It never stores conversation
text, task prompts, responses, artifacts, or credentials in learning ledgers.
"""
from __future__ import annotations

import asyncio
from core.http_auth import bearer_token_from_scope
from dataclasses import asdict
import json
import re
from typing import Any

from api.request_body import RequestBodyTooLarge, read_json_object
from core.auth import BuiltInAuthService
from learning.service import OwnerLearningService
from learning.experience_store import ExperienceStoreError
from learning.preference_store import PreferenceStoreError
from learning.improvement_proposals import ImprovementProposalError

_MAX_BODY_BYTES = 8_000
_TASK_TYPES = frozenset({
    "coding", "research", "writing", "planning", "file_management",
    "question_answering", "workflow", "other",
})
_CRITERIA = frozenset({"accuracy", "clarity", "completeness", "privacy", "speed", "other"})
_IDENTIFIER = re.compile(r"^[a-z][a-z0-9_.-]{0,63}$")


class AuthenticatedLearningAPI:
    """ASGI wrapper exposing learning controls only for the session owner."""

    def __init__(self, app: Any, auth_service: BuiltInAuthService,
                 learning_service: OwnerLearningService):
        if not callable(app):
            raise TypeError("app must be callable")
        if not isinstance(auth_service, BuiltInAuthService):
            raise TypeError("auth_service must be a BuiltInAuthService")
        if not isinstance(learning_service, OwnerLearningService):
            raise TypeError("learning_service must be an OwnerLearningService")
        self.app = app
        self.auth = auth_service
        self.learning = learning_service

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            raise RuntimeError("AuthenticatedLearningAPI supports HTTP ASGI scopes only")
        path = scope.get("path", "/")
        method = scope.get("method", "GET").upper()
        if path != "/v1/learning" and not path.startswith("/v1/learning/"):
            await self.app(scope, receive, send)
            return
        try:
            user = await self._principal(scope)
            if user is None:
                return await self._respond(send, 401, {"error": "authentication_required"})

            if path == "/v1/learning" and method == "DELETE":
                payload = await self._body(receive)
                if set(payload) != {"confirm"} or payload.get("confirm") is not True:
                    return await self._respond(
                        send, 400, {"error": "explicit_learning_erasure_confirmation_required"},
                    )
                try:
                    await asyncio.to_thread(self.learning.delete_owner, user)
                except Exception:
                    return await self._respond(send, 503, {"error": "learning_erasure_unavailable"})
                return await self._respond(send, 200, {
                    "erased": True,
                    "scope": "owner_learning_signals",
                    "account_erasure": False,
                })

            if path == "/v1/learning/consent" and method == "GET":
                try:
                    consent = await asyncio.to_thread(self.learning.consent_state_for_owner, user)
                except Exception:
                    return await self._respond(send, 503, {"error": "learning_unavailable"})
                return await self._respond(send, 200, {"consent": consent})

            if path == "/v1/learning/consent" and method == "PUT":
                payload = await self._body(receive)
                if (set(payload) != {"local_learning", "model_training", "confirm"}
                        or type(payload.get("local_learning")) is not bool
                        or type(payload.get("model_training")) is not bool
                        or payload.get("confirm") is not True):
                    return await self._respond(send, 400, {"error": "explicit_consent_confirmation_required"})
                try:
                    consent = await asyncio.to_thread(
                        self.learning.set_consent, user,
                        local_learning=payload["local_learning"],
                        model_training=payload["model_training"],
                        confirm=True,
                    )
                except ValueError:
                    return await self._respond(send, 400, {"error": "invalid_consent_transition"})
                except Exception:
                    return await self._respond(send, 503, {"error": "learning_unavailable"})
                try:
                    consent = await asyncio.to_thread(self.learning.consent_state_for_owner, user)
                except Exception:
                    return await self._respond(send, 503, {"error": "learning_unavailable"})
                return await self._respond(send, 200, {"consent": consent})

            if path == "/v1/learning/feedback" and method == "POST":
                payload = await self._body(receive)
                # A stable event ID is mandatory so client retries cannot
                # create duplicate learning signals after a lost response.
                required = {
                    "task_type", "rating", "corrected", "consent_epoch",
                    "source_event_id",
                }
                allowed = required
                event_id = payload.get("source_event_id")
                event_id_valid = (
                    isinstance(event_id, str) and bool(event_id.strip())
                    and len(event_id) <= 256
                    and all(33 <= ord(char) <= 126 for char in event_id)
                )
                if (not required.issubset(payload) or set(payload) - allowed
                        or not event_id_valid
                        or not isinstance(payload.get("task_type"), str)
                        or payload.get("task_type") not in _TASK_TYPES
                        or type(payload.get("rating")) is not int
                        or not 1 <= payload["rating"] <= 5
                        or type(payload.get("consent_epoch")) is not int
                        or payload["consent_epoch"] < 0
                        or type(payload.get("corrected")) is not bool):
                    return await self._respond(send, 400, {"error": "invalid_structured_feedback"})
                outcome = "user_corrected" if payload["corrected"] else (
                    "success" if payload["rating"] >= 4
                    else "partial" if payload["rating"] == 3 else "failure"
                )
                try:
                    recorded = await asyncio.to_thread(
                        self.learning.record_user_feedback, user,
                        task_type=payload["task_type"], outcome=outcome,
                        rating=payload["rating"],
                        expected_consent_epoch=payload["consent_epoch"],
                        source_event_id=event_id,
                    )
                except ExperienceStoreError as exc:
                    if "source_event_id_conflicts_with_existing_signal" in str(exc):
                        return await self._respond(send, 409, {"error": "feedback_event_conflict"})
                    return await self._respond(send, 400, {"error": "invalid_structured_feedback"})
                except ValueError:
                    return await self._respond(send, 400, {"error": "invalid_structured_feedback"})
                except Exception:
                    return await self._respond(send, 503, {"error": "learning_unavailable"})
                if not recorded:
                    try:
                        current = await asyncio.to_thread(
                            self.learning.consent_state_for_owner, user,
                        )
                    except Exception:
                        return await self._respond(send, 503, {"error": "learning_unavailable"})
                    if current["consent_epoch"] != payload["consent_epoch"]:
                        return await self._respond(send, 409, {"error": "stale_learning_consent_epoch"})
                    return await self._respond(send, 403, {"error": "local_learning_consent_required"})
                return await self._respond(send, 201, {"recorded": True, "outcome": outcome})

            if path == "/v1/learning/preferences" and method == "GET":
                try:
                    summary = await asyncio.to_thread(self.learning.preference_summary, user)
                except Exception:
                    return await self._respond(send, 503, {"error": "learning_unavailable"})
                return await self._respond(send, 200, summary)

            if path == "/v1/learning/preferences" and method == "POST":
                payload = await self._body(receive)
                required = {
                    "task_type", "preferred_strategy", "rejected_strategy",
                    "criterion", "confirm",
                }
                allowed = required | {"source_event_id"}
                event_id = payload.get("source_event_id")
                event_id_valid = (
                    "source_event_id" not in payload
                    or (isinstance(event_id, str) and bool(event_id.strip())
                        and len(event_id) <= 256
                        and all(33 <= ord(char) <= 126 for char in event_id))
                )
                if (not required.issubset(payload) or set(payload) - allowed
                        or not event_id_valid or payload.get("confirm") is not True
                        or not isinstance(payload.get("task_type"), str)
                        or payload.get("task_type") not in _TASK_TYPES
                        or not isinstance(payload.get("criterion"), str)
                        or payload.get("criterion") not in _CRITERIA
                        or any(not isinstance(payload.get(key), str)
                               or not _IDENTIFIER.fullmatch(payload[key])
                               for key in ("preferred_strategy", "rejected_strategy"))
                        or payload.get("preferred_strategy") == payload.get("rejected_strategy")):
                    return await self._respond(send, 400, {"error": "invalid_explicit_preference_feedback"})
                try:
                    recorded = await asyncio.to_thread(
                        self.learning.record_preference, user,
                        task_type=payload["task_type"],
                        preferred_strategy=payload["preferred_strategy"],
                        rejected_strategy=payload["rejected_strategy"],
                        criterion=payload["criterion"], source_event_id=event_id,
                    )
                except PreferenceStoreError as exc:
                    if "source_event_id_conflicts_with_existing_comparison" in str(exc):
                        return await self._respond(send, 409, {"error": "preference_event_conflict"})
                    return await self._respond(send, 400, {"error": "invalid_explicit_preference_feedback"})
                except ValueError:
                    return await self._respond(send, 400, {"error": "invalid_explicit_preference_feedback"})
                except Exception:
                    return await self._respond(send, 503, {"error": "learning_unavailable"})
                if not recorded:
                    return await self._respond(send, 403, {"error": "local_learning_consent_required"})
                return await self._respond(send, 201, {"recorded": True})

            if path == "/v1/learning/insights" and method == "GET":
                try:
                    insights = await asyncio.to_thread(self.learning.insights, user)
                except Exception:
                    return await self._respond(send, 503, {"error": "learning_unavailable"})
                return await self._respond(send, 200, {"insights": insights})

            if path == "/v1/learning/proposals" and method == "GET":
                try:
                    proposals = await asyncio.to_thread(
                        self.learning.list_improvement_proposals, user,
                    )
                except ImprovementProposalError:
                    return await self._respond(send, 503, {"error": "learning_proposals_unavailable"})
                except Exception:
                    return await self._respond(send, 503, {"error": "learning_unavailable"})
                return await self._respond(send, 200, {
                    "proposals": [asdict(item) for item in proposals],
                })

            if path == "/v1/learning/proposals/generate" and method == "POST":
                payload = await self._body(receive)
                if (set(payload) - {"min_samples", "failure_threshold"}
                        or ("min_samples" in payload and (
                            type(payload["min_samples"]) is not int
                            or not 1 <= payload["min_samples"] <= 10_000
                        ))
                        or ("failure_threshold" in payload and (
                            isinstance(payload["failure_threshold"], bool)
                            or not isinstance(payload["failure_threshold"], (int, float))
                            or not 0 <= payload["failure_threshold"] <= 1
                        ))):
                    return await self._respond(send, 400, {"error": "invalid_proposal_generation_options"})
                try:
                    consent = await asyncio.to_thread(self.learning.get_consent, user)
                    if consent.get("local_learning") is not True:
                        return await self._respond(send, 403, {"error": "local_learning_consent_required"})
                    proposals = await asyncio.to_thread(
                        self.learning.generate_improvement_proposals, user,
                        min_samples=payload.get("min_samples", 5),
                        failure_threshold=payload.get("failure_threshold", 0.4),
                    )
                except ImprovementProposalError:
                    return await self._respond(send, 503, {"error": "learning_proposals_unavailable"})
                except ValueError:
                    return await self._respond(send, 400, {"error": "invalid_proposal_generation_options"})
                except Exception:
                    return await self._respond(send, 503, {"error": "learning_unavailable"})
                return await self._respond(send, 200, {
                    "proposals": [asdict(item) for item in proposals],
                    "recommendation_only": True,
                    "auto_applied": False,
                })

            dismiss_match = re.fullmatch(
                r"/v1/learning/proposals/(insight-[0-9a-f]{20})/dismiss", path,
            )
            if dismiss_match is not None and method == "POST":
                payload = await self._body(receive)
                if payload != {"confirm": True}:
                    return await self._respond(send, 400, {"error": "explicit_dismissal_confirmation_required"})
                try:
                    proposal = await asyncio.to_thread(
                        self.learning.dismiss_improvement_proposal,
                        user, dismiss_match.group(1),
                    )
                except ImprovementProposalError as exc:
                    if str(exc) == "proposal_not_found":
                        return await self._respond(send, 404, {"error": "proposal_not_found"})
                    if str(exc) == "proposal_not_pending":
                        return await self._respond(send, 409, {"error": "proposal_not_pending"})
                    return await self._respond(send, 503, {"error": "learning_proposals_unavailable"})
                except PermissionError:
                    return await self._respond(send, 403, {"error": "local_learning_consent_required"})
                except Exception:
                    return await self._respond(send, 503, {"error": "learning_unavailable"})
                return await self._respond(send, 200, {
                    "proposal": asdict(proposal),
                    "recommendation_only": True,
                    "auto_applied": False,
                })

            if path.startswith("/v1/learning/recommendations/") and method == "GET":
                match = re.fullmatch(r"/v1/learning/recommendations/([a-z][a-z0-9_]{0,39})", path)
                if match is None or match.group(1) not in _TASK_TYPES:
                    return await self._respond(send, 400, {"error": "invalid_task_type"})
                try:
                    recommendation = await asyncio.to_thread(
                        self.learning.preference_recommendation, user,
                        task_type=match.group(1),
                    )
                except Exception:
                    return await self._respond(send, 503, {"error": "learning_unavailable"})
                return await self._respond(send, 200, {"recommendation": recommendation})

            return await self._respond(send, 405 if path in {
                "/v1/learning", "/v1/learning/consent", "/v1/learning/feedback",
                "/v1/learning/preferences", "/v1/learning/insights",
                "/v1/learning/proposals", "/v1/learning/proposals/generate",
            } or re.fullmatch(r"/v1/learning/proposals/insight-[0-9a-f]{20}/dismiss", path) else 404,
                {"error": "method_not_allowed" if path in {
                    "/v1/learning", "/v1/learning/consent", "/v1/learning/feedback",
                    "/v1/learning/preferences", "/v1/learning/insights",
                    "/v1/learning/proposals", "/v1/learning/proposals/generate",
                } or re.fullmatch(r"/v1/learning/proposals/insight-[0-9a-f]{20}/dismiss", path)
                 else "not_found"})
        except RequestBodyTooLarge:
            return await self._respond(send, 413, {"error": "request_too_large"})
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
            return await self._respond(send, 400, {"error": "invalid_request"})

    async def _principal(self, scope):
        token = bearer_token_from_scope(scope)
        if token is None:
            return None
        return await asyncio.to_thread(self.auth.resolve_session, token)

    @staticmethod
    async def _body(receive):
        return await read_json_object(receive, _MAX_BODY_BYTES)

    @staticmethod
    async def _respond(send, status, payload):
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        await send({
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json; charset=utf-8"),
                (b"content-length", str(len(body)).encode("ascii")),
                (b"cache-control", b"no-store"),
                (b"x-content-type-options", b"nosniff"),
            ],
        })
        await send({"type": "http.response.body", "body": body})
