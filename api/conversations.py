"""Dependency-free ASGI HTTP API for authenticated Yuki conversations.

Account creation/bootstrap is intentionally out of band. The embedding
application constructs auth, provider, guarded tools and conversation services.
No request-supplied owner IDs or tool schemas are trusted.
"""
from __future__ import annotations

import asyncio
import json
import ipaddress
import re
import queue
import threading
from typing import Any, Callable

from core.auth import AuthenticationError, BuiltInAuthService
from core.conversation_service import ConversationService
from core.tool_execution_context import ToolExecutionContext
from core.conversation_store import (
    AccountErasureInProgress,
    ConversationConflict,
    ConversationNotFound,
    ConversationError,
)
from learning.experience_store import ExperienceStoreError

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
        provider_selection_authorizer: Callable[[Any, str], None] | None = None,
        memory_consent_store: Any | None = None,
        memory_service: Any | None = None,
        learning_service: Any | None = None,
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
        if provider_selection_authorizer is not None and not callable(provider_selection_authorizer):
            raise TypeError("provider_selection_authorizer must be callable")
        self.provider_selection_authorizer = provider_selection_authorizer
        if memory_consent_store is not None and (
            not callable(getattr(memory_consent_store, "is_enabled", None))
            or not callable(getattr(memory_consent_store, "set_enabled", None))
        ):
            raise TypeError("memory_consent_store must expose is_enabled() and set_enabled().")
        self.memory_consent_store = memory_consent_store
        if memory_service is not None and not all(
            callable(getattr(memory_service, name, None))
            for name in ("remember", "list", "forget")
        ):
            raise TypeError("memory_service must provide remember(), list() and forget().")
        if (memory_service is not None and memory_consent_store is not None
                and getattr(memory_service, "consent", None) is not memory_consent_store):
            raise ValueError("memory_service_and_consent_store_must_share_state")
        if memory_service is not None and memory_consent_store is None:
            raise ValueError("memory_service_requires_consent_store")
        self.memory_service = memory_service
        if learning_service is not None and not all(
            callable(getattr(learning_service, name, None))
            for name in (
                "get_consent", "set_consent", "record_user_feedback",
                "summary", "insights", "delete_all",
            )
        ):
            raise TypeError("learning_service must expose consent, summary and deletion operations.")
        self.learning_service = learning_service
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
                peer = scope.get("client")
                raw_ip = peer[0] if isinstance(peer, (tuple, list)) and peer else "unknown"
                try:
                    client_ip = ipaddress.ip_address(raw_ip).compressed
                except (ValueError, TypeError):
                    client_ip = "unknown"
                try:
                    retry_after = await asyncio.to_thread(
                        self.auth.consume_login_rate_limit, payload["username"], client_ip
                    )
                except Exception:
                    return await self._respond(send, 503, {"error": "login_temporarily_unavailable"})
                if retry_after:
                    return await self._respond(send, 429, {
                        "error": "too_many_login_attempts", "retry_after": retry_after,
                    }, headers=[(b"retry-after", str(retry_after).encode("ascii"))])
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

            user, session_token = await self._principal(scope)
            if user is None:
                return await self._respond(send, 401, {"error": "authentication_required"})

            if path == "/v1/memory/consent" and method == "GET":
                if self.memory_consent_store is None:
                    return await self._respond(send, 503, {"error": "memory_consent_unavailable"})
                try:
                    enabled = await asyncio.to_thread(
                        self.memory_consent_store.is_enabled, user.user_id
                    )
                except Exception:
                    return await self._respond(send, 503, {"error": "memory_consent_unavailable"})
                return await self._respond(send, 200, {"enabled": enabled})

            if path == "/v1/memory/consent" and method == "PUT":
                if self.memory_consent_store is None:
                    return await self._respond(send, 503, {"error": "memory_consent_unavailable"})
                payload = await self._body(receive)
                if set(payload) != {"enabled", "confirm"} or type(payload.get("enabled")) is not bool or payload.get("confirm") is not True:
                    return await self._respond(send, 400, {"error": "explicit_confirmation_required"})
                try:
                    await asyncio.to_thread(
                        self.memory_consent_store.set_enabled, user.user_id, payload["enabled"]
                    )
                except Exception:
                    return await self._respond(send, 503, {"error": "memory_consent_unavailable"})
                return await self._respond(send, 200, {"enabled": payload["enabled"]})

            if path == "/v1/memory" and method in {"GET", "POST"}:
                if self.memory_service is None:
                    return await self._respond(send, 503, {"error": "memory_unavailable"})
                if method == "GET":
                    try:
                        items = await asyncio.to_thread(self.memory_service.list, user, limit=50)
                    except Exception:
                        return await self._respond(send, 503, {"error": "memory_unavailable"})
                    return await self._respond(send, 200, {"memories": items})
                payload = await self._body(receive)
                if set(payload) - {"text", "category", "confirm"} or not isinstance(payload.get("text"), str):
                    return await self._respond(send, 400, {"error": "invalid_request"})
                if payload.get("confirm") is not True:
                    return await self._respond(send, 400, {"error": "explicit_confirmation_required"})
                category = payload.get("category", "note")
                if not isinstance(category, str):
                    return await self._respond(send, 400, {"error": "invalid_request"})
                try:
                    item = await asyncio.to_thread(
                        self.memory_service.remember, user, payload["text"], category=category
                    )
                except (ValueError, TypeError):
                    return await self._respond(send, 400, {"error": "invalid_request"})
                except Exception:
                    return await self._respond(send, 503, {"error": "memory_unavailable"})
                return await self._respond(send, 201, {"memory": item})

            memory_match = re.fullmatch(r"/v1/memory/([^/]+)", path)
            if memory_match and method == "DELETE":
                if self.memory_service is None:
                    return await self._respond(send, 503, {"error": "memory_unavailable"})
                memory_id = memory_match.group(1)
                if len(memory_id) > 128:
                    return await self._respond(send, 404, {"error": "not_found"})
                try:
                    deleted = await asyncio.to_thread(self.memory_service.forget, user, memory_id)
                except Exception:
                    return await self._respond(send, 503, {"error": "memory_unavailable"})
                return await self._respond(send, 200, {"deleted": bool(deleted)})

            if path == "/v1/learning/consent" and method == "GET":
                if self.learning_service is None:
                    return await self._respond(send, 503, {"error": "learning_unavailable"})
                try:
                    consent = await asyncio.to_thread(self.learning_service.get_consent, user)
                except Exception:
                    return await self._respond(send, 503, {"error": "learning_unavailable"})
                return await self._respond(send, 200, consent)

            if path == "/v1/learning/consent" and method == "PUT":
                if self.learning_service is None:
                    return await self._respond(send, 503, {"error": "learning_unavailable"})
                payload = await self._body(receive)
                if (set(payload) != {"local_learning", "model_training", "confirm"}
                        or type(payload.get("local_learning")) is not bool
                        or type(payload.get("model_training")) is not bool
                        or payload.get("confirm") is not True):
                    return await self._respond(send, 400, {"error": "explicit_learning_consent_required"})
                try:
                    consent = await asyncio.to_thread(
                        self.learning_service.set_consent, user,
                        local_learning=payload["local_learning"],
                        model_training=payload["model_training"],
                        confirm=True,
                    )
                except ValueError as exc:
                    code = str(exc)
                    if code not in {"model_training_requires_local_learning"}:
                        code = "invalid_learning_consent"
                    return await self._respond(send, 400, {"error": code})
                except Exception:
                    return await self._respond(send, 503, {"error": "learning_unavailable"})
                return await self._respond(send, 200, consent)

            if path == "/v1/learning/feedback" and method == "POST":
                if self.learning_service is None:
                    return await self._respond(send, 503, {"error": "learning_unavailable"})
                payload = await self._body(receive)
                allowed = {"task_type", "outcome", "rating", "source_event_id"}
                event_id = payload.get("source_event_id")
                event_id_valid = (
                    "source_event_id" not in payload
                    or (
                        isinstance(event_id, str) and bool(event_id.strip())
                        and len(event_id) <= 256
                        and all(33 <= ord(char) <= 126 for char in event_id)
                    )
                )
                if (not {"task_type", "outcome", "rating"}.issubset(payload)
                        or set(payload) - allowed or not event_id_valid
                        or not isinstance(payload.get("task_type"), str)
                        or type(payload.get("rating")) is not int
                        or not 1 <= payload["rating"] <= 5):
                    return await self._respond(send, 400, {"error": "invalid_structured_feedback"})
                expected_outcome = (
                    "success" if payload["rating"] >= 4
                    else "partial" if payload["rating"] == 3
                    else "failure"
                )
                if payload.get("outcome") != expected_outcome:
                    return await self._respond(send, 400, {
                        "error": "feedback_outcome_rating_mismatch"
                    })
                try:
                    recorded = await asyncio.to_thread(
                        self.learning_service.record_user_feedback, user,
                        task_type=payload["task_type"],
                        outcome=expected_outcome, rating=payload["rating"],
                        source_event_id=event_id,
                    )
                except ExperienceStoreError as exc:
                    if "source_event_id_conflicts_with_existing_signal" in str(exc):
                        return await self._respond(send, 409, {
                            "error": "feedback_event_conflict"
                        })
                    return await self._respond(send, 400, {
                        "error": "invalid_structured_feedback"
                    })
                except Exception:
                    return await self._respond(send, 503, {
                        "error": "learning_unavailable"
                    })
                if not recorded:
                    return await self._respond(send, 409, {"error": "learning_consent_required"})
                return await self._respond(send, 201, {"recorded": True})

            if path == "/v1/learning/summary" and method == "GET":
                if self.learning_service is None:
                    return await self._respond(send, 503, {"error": "learning_unavailable"})
                try:
                    summary = await asyncio.to_thread(self.learning_service.summary, user)
                except Exception:
                    return await self._respond(send, 503, {"error": "learning_unavailable"})
                return await self._respond(send, 200, summary)

            if path == "/v1/learning/preferences" and method == "GET":
                if (self.learning_service is None
                        or not callable(getattr(self.learning_service, "preference_summary", None))):
                    return await self._respond(send, 503, {"error": "learning_unavailable"})
                try:
                    summary = await asyncio.to_thread(
                        self.learning_service.preference_summary, user
                    )
                except Exception:
                    return await self._respond(send, 503, {"error": "learning_unavailable"})
                return await self._respond(send, 200, summary)

            if method == "GET" and path.startswith("/v1/learning/strategy-recommendations/"):
                if (self.learning_service is None
                        or not callable(getattr(self.learning_service, "strategy_recommendation", None))):
                    return await self._respond(send, 503, {"error": "learning_unavailable"})
                match = re.fullmatch(
                    r"/v1/learning/strategy-recommendations/([a-z][a-z0-9_]{0,39})", path,
                )
                if match is None:
                    return await self._respond(send, 400, {"error": "invalid_task_type"})
                try:
                    recommendation = await asyncio.to_thread(
                        self.learning_service.strategy_recommendation,
                        user, task_type=match.group(1),
                    )
                except ValueError:
                    return await self._respond(send, 400, {"error": "invalid_task_type"})
                except Exception:
                    return await self._respond(send, 503, {"error": "learning_unavailable"})
                return await self._respond(send, 200, {"recommendation": recommendation})

            if method == "GET" and path.startswith("/v1/learning/recommendations/"):
                if (self.learning_service is None
                        or not callable(getattr(self.learning_service, "preference_recommendation", None))):
                    return await self._respond(send, 503, {"error": "learning_unavailable"})
                match = re.fullmatch(
                    r"/v1/learning/recommendations/([a-z][a-z0-9_]{0,39})", path,
                )
                if match is None:
                    return await self._respond(send, 400, {"error": "invalid_task_type"})
                try:
                    recommendation = await asyncio.to_thread(
                        self.learning_service.preference_recommendation,
                        user, task_type=match.group(1),
                    )
                except ValueError:
                    return await self._respond(send, 400, {"error": "invalid_task_type"})
                except Exception:
                    return await self._respond(send, 503, {"error": "learning_unavailable"})
                return await self._respond(send, 200, {"recommendation": recommendation})

            if path == "/v1/learning/preferences" and method == "POST":
                if (self.learning_service is None
                        or not callable(getattr(self.learning_service, "record_preference", None))):
                    return await self._respond(send, 503, {"error": "learning_unavailable"})
                payload = await self._body(receive)
                expected = {
                    "task_type", "preferred_strategy", "rejected_strategy",
                    "criterion", "confirm",
                }
                allowed = expected | {"source_event_id"}
                event_id = payload.get("source_event_id")
                event_id_valid = (
                    "source_event_id" not in payload
                    or (
                        isinstance(event_id, str) and bool(event_id.strip())
                        and len(event_id) <= 256
                        and all(33 <= ord(char) <= 126 for char in event_id)
                    )
                )
                if (not expected.issubset(payload) or set(payload) - allowed
                        or payload.get("confirm") is not True or not event_id_valid
                        or any(not isinstance(payload.get(key), str)
                               for key in ("task_type", "preferred_strategy",
                                           "rejected_strategy", "criterion"))
                        or any(len(payload[key]) > 64 for key in (
                            "task_type", "preferred_strategy",
                            "rejected_strategy", "criterion",
                        ))):
                    return await self._respond(send, 400, {
                        "error": "explicit_preference_feedback_required"
                    })
                try:
                    recorded = await asyncio.to_thread(
                        self.learning_service.record_preference, user,
                        task_type=payload["task_type"],
                        preferred_strategy=payload["preferred_strategy"],
                        rejected_strategy=payload["rejected_strategy"],
                        criterion=payload["criterion"],
                        source_event_id=event_id,
                    )
                except ValueError:
                    return await self._respond(send, 400, {"error": "invalid_preference_feedback"})
                except Exception:
                    return await self._respond(send, 503, {"error": "learning_unavailable"})
                if not recorded:
                    return await self._respond(send, 403, {
                        "error": "local_learning_consent_required"
                    })
                return await self._respond(send, 201, {"recorded": True})

            if path == "/v1/learning/insights" and method == "GET":
                if self.learning_service is None:
                    return await self._respond(send, 503, {"error": "learning_unavailable"})
                try:
                    insights = await asyncio.to_thread(self.learning_service.insights, user)
                except Exception:
                    return await self._respond(send, 503, {"error": "learning_unavailable"})
                return await self._respond(send, 200, {"insights": insights})

            if path == "/v1/learning" and method == "DELETE":
                if self.learning_service is None:
                    return await self._respond(send, 503, {"error": "learning_unavailable"})
                payload = await self._body(receive)
                if set(payload) != {"confirm"} or payload.get("confirm") is not True:
                    return await self._respond(send, 400, {"error": "explicit_confirmation_required"})
                try:
                    await asyncio.to_thread(self.learning_service.delete_all, user)
                except Exception:
                    return await self._respond(send, 503, {"error": "learning_unavailable"})
                return await self._respond(send, 200, {"deleted": True})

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
                    if self.provider_selection_authorizer is not None:
                        self.provider_selection_authorizer(user, payload["provider"].strip().lower())
                    selected = self.provider_selector(payload["provider"])
                except PermissionError:
                    return await self._respond(send, 403, {"error": "provider_selection_not_authorized"})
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

            delete_match = re.fullmatch(r"/v1/conversations/([^/]+)", path)
            if delete_match and method == "DELETE":
                conversation_id = delete_match.group(1)
                if not _CONVERSATION_ID.fullmatch(conversation_id):
                    return await self._respond(send, 404, {"error": "not_found"})
                with self._active_lock:
                    active = any(
                        key[0] == user.user_id and key[1] == conversation_id
                        for key in self._active_generations
                    )
                if active:
                    return await self._respond(send, 409, {"error": "generation_active"})
                try:
                    await asyncio.to_thread(
                        self.conversations.store.delete_conversation,
                        owner_id=user.user_id,
                        conversation_id=conversation_id,
                    )
                except AccountErasureInProgress:
                    return await self._respond(send, 409, {"error": "account_erasure_in_progress"})
                except ConversationConflict:
                    return await self._respond(send, 409, {"error": "generation_active"})
                return await self._respond(send, 200, {"deleted": True})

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
                if (set(payload) != required
                        or not isinstance(payload.get("content"), str)
                        or not isinstance(payload.get("request_id"), str)
                        or not payload["request_id"].strip()
                        or len(payload["request_id"]) > 160
                        or "\x00" in payload["request_id"]
                        or type(payload.get("expected_version")) is not int
                        or payload["expected_version"] < 0):
                    return await self._respond(send, 400, {"error": "invalid_request"})
                tools = self.tools_for_user(user)
                if not isinstance(tools, list) or len(tools) > 32:
                    return await self._respond(send, 500, {"error": "tool_configuration_error"})
                execution_context = ToolExecutionContext(
                    actor_id=user.user_id, session_token=session_token,
                    request_id=payload["request_id"],
                )
                return await self._stream_reply(
                    send, receive=receive, owner_id=user.user_id, conversation_id=conversation_id,
                    payload=payload, tools=tools, execution_context=execution_context,
                )

            if match and method == "GET":
                try:
                    query = self._query(scope)
                    after = query.get("after_sequence")
                    if after is None:
                        after_sequence = None
                    elif (
                        not isinstance(after, str)
                        or not after.isascii()
                        or not after.isdecimal()
                        or len(after) > 19
                    ):
                        raise ValueError("invalid sequence")
                    else:
                        after_sequence = int(after)
                        if after_sequence > 9_223_372_036_854_775_807:
                            raise ValueError("sequence exceeds storage integer range")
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
                if (not isinstance(payload["content"], str)
                        or not isinstance(payload["request_id"], str)
                        or not payload["request_id"].strip()
                        or len(payload["request_id"]) > 160
                        or "\x00" in payload["request_id"]
                        or type(payload["expected_version"]) is not int
                        or payload["expected_version"] < 0):
                    return await self._respond(send, 400, {"error": "invalid_request"})
                tools = self.tools_for_user(user)
                if not isinstance(tools, list) or len(tools) > 32:
                    return await self._respond(send, 500, {"error": "tool_configuration_error"})
                execution_context = ToolExecutionContext(
                    actor_id=user.user_id, session_token=session_token,
                    request_id=payload["request_id"],
                )
                result = await asyncio.to_thread(
                    self.conversations.reply,
                    owner_id=user.user_id,
                    conversation_id=match.group(1),
                    user_text=payload["content"],
                    request_id=payload["request_id"],
                    expected_version=payload["expected_version"],
                    tools=tools,
                    execution_context=execution_context,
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

    async def _stream_reply(self, send, *, receive, owner_id, conversation_id, payload, tools, execution_context):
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
                    execution_context=execution_context,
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
        raw_bytes = scope.get("query_string", b"")
        if not isinstance(raw_bytes, bytes) or len(raw_bytes) > 2048:
            raise ValueError("invalid query string")
        raw = raw_bytes.decode("utf-8", "strict")
        parsed = parse_qs(
            raw, keep_blank_values=True, strict_parsing=True,
            encoding="utf-8", errors="strict", max_num_fields=8,
        )
        if any(len(values) != 1 for values in parsed.values()):
            raise ValueError("duplicate query parameter")
        return {key: values[0] for key, values in parsed.items()}

    @staticmethod
    async def _respond(send, status, payload, *, headers=()):
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        await send({
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json; charset=utf-8"),
                (b"content-length", str(len(body)).encode("ascii")),
                (b"cache-control", b"no-store"),
                (b"x-content-type-options", b"nosniff"),
                *headers,
            ],
        })
        await send({"type": "http.response.body", "body": body})
