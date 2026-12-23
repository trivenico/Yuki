"""Authenticated, owner-scoped HTTP API for consent-aware learning signals.

The API accepts only bounded structured feedback. It never stores conversation
text, task prompts, responses, artifacts, or credentials in learning ledgers.
"""
from __future__ import annotations

import asyncio
import json
import re
from typing import Any

from api.request_body import RequestBodyTooLarge, read_json_object
from core.auth import BuiltInAuthService
from learning.service import OwnerLearningService
from learning.experience_store import ExperienceStoreError
from learning.preference_store import PreferenceStoreError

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
        if not path.startswith("/v1/learning/"):
            await self.app(scope, receive, send)
            return
        try:
            user = await self._principal(scope)
            if user is None:
                return await self._respond(send, 401, {"error": "authentication_required"})

            if path == "/v1/learning/consent" and method == "GET":
                try:
                    consent = await asyncio.to_thread(self.learning.get_consent, user)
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
                return await self._respond(send, 200, {"consent": consent})

            if path == "/v1/learning/feedback" and method == "POST":
                payload = await self._body(receive)
                required = {"task_type", "rating", "corrected"}
                allowed = required | {"source_event_id"}
                event_id = payload.get("source_event_id")
                event_id_valid = (
                    "source_event_id" not in payload
                    or (isinstance(event_id, str) and bool(event_id.strip())
                        and len(event_id) <= 256
                        and all(33 <= ord(char) <= 126 for char in event_id))
                )
                if (not required.issubset(payload) or set(payload) - allowed
                        or not event_id_valid
                        or not isinstance(payload.get("task_type"), str)
                        or payload.get("task_type") not in _TASK_TYPES
                        or type(payload.get("rating")) is not int
                        or not 1 <= payload["rating"] <= 5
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
                        rating=payload["rating"], source_event_id=event_id,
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
                "/v1/learning/consent", "/v1/learning/feedback",
                "/v1/learning/preferences", "/v1/learning/insights",
            } else 404, {"error": "method_not_allowed" if path in {
                "/v1/learning/consent", "/v1/learning/feedback",
                "/v1/learning/preferences", "/v1/learning/insights",
            } else "not_found"})
        except RequestBodyTooLarge:
            return await self._respond(send, 413, {"error": "request_too_large"})
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
            return await self._respond(send, 400, {"error": "invalid_request"})

    async def _principal(self, scope):
        # ASGI preserves duplicate header fields. Never collapse Authorization
        # into a dict: different servers/proxies may select different copies.
        authorization_values = [
            value for key, value in scope.get("headers", [])
            if isinstance(key, bytes) and key.lower() == b"authorization"
        ]
        if len(authorization_values) != 1:
            return None
        raw_authorization = authorization_values[0]
        if not isinstance(raw_authorization, bytes):
            return None
        authorization = raw_authorization.decode("latin-1")
        scheme, separator, token = authorization.partition(" ")
        # Require one unambiguous bearer credential; reject tabs, repeated
        # spaces and whitespace-padded tokens instead of normalizing them.
        if (
            not separator
            or scheme.lower() != "bearer"
            or not token
            or len(token) > 256
            or token != token.strip()
            or any(char.isspace() for char in token)
        ):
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
