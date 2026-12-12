"""Dependency-free ASGI HTTP API for authenticated Yuki conversations.

Account creation/bootstrap is intentionally out of band. The embedding
application constructs auth, provider, guarded tools and conversation services.
No request-supplied owner IDs or tool schemas are trusted.
"""
from __future__ import annotations

import asyncio
import copy
import json
import re
import queue
import threading
from typing import Any, Callable

from api.auth_headers import single_authorization_header

from core.auth import AuthenticationError, BuiltInAuthService
from core.conversation_service import ConversationService
from core.semantic_verification_audit import SemanticVerificationAuditStore
from core.task_result_context_provider import TaskResultContextError
from core.conversation_store import (
    ConversationConflict,
    ConversationNotFound,
    ConversationIntegrityError,
    ConversationError,
)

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
        semantic_verification_audit: SemanticVerificationAuditStore | None = None,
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
        if semantic_verification_audit is not None and not isinstance(
            semantic_verification_audit, SemanticVerificationAuditStore
        ):
            raise TypeError("semantic_verification_audit must be a SemanticVerificationAuditStore.")
        self.semantic_verification_audit = semantic_verification_audit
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

            user, _ = await self._principal(scope)
            if user is None:
                return await self._respond(send, 401, {"error": "authentication_required"})

            if method == "GET" and path == "/v1/diagnostics/semantic-verification":
                if self.semantic_verification_audit is None:
                    return await self._respond(send, 503, {"error": "semantic_verification_audit_unavailable"})
                query = self._query(scope)
                if set(query) - {"limit"}:
                    return await self._respond(send, 400, {"error": "invalid_pagination"})
                try:
                    limit = int(query.get("limit", "50"))
                except (TypeError, ValueError):
                    return await self._respond(send, 400, {"error": "invalid_pagination"})
                if not 1 <= limit <= 100:
                    return await self._respond(send, 400, {"error": "invalid_pagination"})
                records = await asyncio.to_thread(
                    self.semantic_verification_audit.recent,
                    owner_id=user.user_id, limit=limit,
                )
                # Expose operational counts only. Do not return answer digests,
                # evidence-reference digests, or verifier endpoint/model identity.
                safe_records = [{
                    key: record[key] for key in (
                        "event_id", "conversation_id", "created_at", "outcome",
                        "claim_count", "supported_count", "unsupported_count",
                        "uncertain_count", "reason_code", "schema_version",
                    ) if key in record
                } for record in records]
                return await self._respond(send, 200, {"records": safe_records, "limit": limit})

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


            approval_match = re.fullmatch(r"/v1/conversations/([^/]+)/approvals/([A-Za-z0-9_-]{16,128})", path)
            if approval_match and method in {"GET", "POST"}:
                conversation_id, pending_id = approval_match.groups()
                if not _CONVERSATION_ID.fullmatch(conversation_id):
                    return await self._respond(send, 404, {"error": "not_found"})
                if method == "GET":
                    preview = await asyncio.to_thread(
                        self.conversations.preview_approval,
                        owner_id=user.user_id, conversation_id=conversation_id,
                        pending_id=pending_id,
                    )
                    return await self._respond(send, 200, preview)
                payload = await self._body(receive)
                if (set(payload) != {"action_digest", "decision"}
                        or payload.get("decision") not in {"approve", "deny"}
                        or not isinstance(payload.get("action_digest"), str)):
                    return await self._respond(send, 400, {"error": "invalid_request"})
                outcome = await asyncio.to_thread(
                    self.conversations.resolve_approval,
                    owner_id=user.user_id, conversation_id=conversation_id,
                    pending_id=pending_id, action_digest=payload["action_digest"],
                    decision=payload["decision"],
                )
                if not isinstance(outcome, dict):
                    return await self._respond(send, 500, {"error": "approval_response_invalid"})
                # Defense in depth: never serialize raw tool/provider output here.
                safe_outcome = {
                    key: outcome[key]
                    for key in ("pending_id", "status", "approved")
                    if key in outcome
                }
                return await self._respond(send, 200, safe_outcome)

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

            tool_operations_match = re.fullmatch(
                r"/v1/conversations/([^/]+)/tool-operations", path
            )
            if tool_operations_match and method == "GET":
                conversation_id = tool_operations_match.group(1)
                if not _CONVERSATION_ID.fullmatch(conversation_id):
                    return await self._respond(send, 404, {"error": "not_found"})
                query = self._query(scope)
                if set(query) - {"limit"}:
                    return await self._respond(send, 400, {"error": "invalid_pagination"})
                try:
                    limit = int(query.get("limit", "50"))
                except (TypeError, ValueError):
                    return await self._respond(send, 400, {"error": "invalid_pagination"})
                if not 1 <= limit <= 100:
                    return await self._respond(send, 400, {"error": "invalid_pagination"})
                records = await asyncio.to_thread(
                    self.conversations.tool_recovery_status,
                    owner_id=user.user_id, conversation_id=conversation_id, limit=limit,
                )
                return await self._respond(send, 200, {
                    "operations": records, "limit": limit, "review_only": True,
                })
            memory_operations_match = re.fullmatch(
                r"/v1/conversations/([^/]+)/memory-operations", path
            )
            if memory_operations_match and method == "GET":
                conversation_id = memory_operations_match.group(1)
                if not _CONVERSATION_ID.fullmatch(conversation_id):
                    return await self._respond(send, 404, {"error": "not_found"})
                query = self._query(scope)
                if set(query) - {"limit"}:
                    return await self._respond(send, 400, {"error": "invalid_pagination"})
                try:
                    limit = int(query.get("limit", "50"))
                except (TypeError, ValueError):
                    return await self._respond(send, 400, {"error": "invalid_pagination"})
                if not 1 <= limit <= 100:
                    return await self._respond(send, 400, {"error": "invalid_pagination"})
                records = await asyncio.to_thread(
                    self.conversations.store.list_unresolved_memory_operations,
                    owner_id=user.user_id, conversation_id=conversation_id, limit=limit,
                )
                return await self._respond(send, 200, {
                    "operations": records, "limit": limit,
                    "review_only": True,
                })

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
                if (set(payload) - (required | {"task_result_id"}) or not required.issubset(payload)
                        or ("task_result_id" in payload and payload["task_result_id"] is not None
                            and (not isinstance(payload["task_result_id"], str)
                                 or not payload["task_result_id"].strip()
                                 or len(payload["task_result_id"]) > 128))
                        or not isinstance(payload.get("content"), str) or not isinstance(payload.get("request_id"), str) or type(payload.get("expected_version")) is not int):
                    return await self._respond(send, 400, {"error": "invalid_request"})
                try:
                    tools = self._snapshot_tools(user)
                except Exception:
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
                if (set(payload) - (required | {"task_result_id"}) or not required.issubset(payload)
                        or ("task_result_id" in payload and payload["task_result_id"] is not None
                            and (not isinstance(payload["task_result_id"], str)
                                 or not payload["task_result_id"].strip()
                                 or len(payload["task_result_id"]) > 128))):
                    return await self._respond(send, 400, {"error": "invalid_request"})
                if not isinstance(payload["content"], str) or not isinstance(payload["request_id"], str):
                    return await self._respond(send, 400, {"error": "invalid_request"})
                if type(payload["expected_version"]) is not int:
                    return await self._respond(send, 400, {"error": "invalid_request"})
                try:
                    tools = self._snapshot_tools(user)
                except Exception:
                    return await self._respond(send, 500, {"error": "tool_configuration_error"})
                result = await asyncio.to_thread(
                    self.conversations.reply,
                    owner_id=user.user_id,
                    conversation_id=match.group(1),
                    user_text=payload["content"],
                    request_id=payload["request_id"],
                    expected_version=payload["expected_version"],
                    tools=tools,
                    task_result_id=payload.get("task_result_id"),
                )
                return await self._respond(send, 200, result)

            return await self._respond(send, 404, {"error": "not_found"})
        except ConversationIntegrityError:
            # Persisted answer/provenance mismatch is server-side corruption,
            # never a malformed client request. Keep the response generic.
            return await self._respond(send, 500, {"error": "conversation_integrity_failure"})
        except TaskResultContextError:
            return await self._respond(send, 404, {"error": "task_result_unavailable"})
        except ConversationNotFound:
            return await self._respond(send, 404, {"error": "not_found"})
        except ConversationConflict:
            return await self._respond(send, 409, {"error": "conversation_conflict"})
        except (ValueError, ConversationError):
            return await self._respond(send, 400, {"error": "invalid_request"})
        except Exception:
            # Never leak credentials, provider output, SQL, or internal traces.
            return await self._respond(send, 500, {"error": "internal_error"})

    def _snapshot_tools(self, user):
        """Freeze the authenticated user's tool definitions for this turn."""
        configured = self.tools_for_user(user)
        if not isinstance(configured, list) or len(configured) > 32:
            raise ValueError("invalid tool configuration")
        if any(not isinstance(item, dict) for item in configured):
            raise ValueError("tool definitions must be objects")
        # Tool schemas are nested mutable data. A deep snapshot prevents a
        # concurrent policy/configuration update from changing the in-flight
        # request after authorization and before provider dispatch.
        return copy.deepcopy(configured)

    async def _stream_reply(self, send, *, receive, owner_id, conversation_id, payload, tools):
        """Run synchronous generation off-loop and emit bounded SSE events."""
        loop = asyncio.get_running_loop()
        events = asyncio.Queue(maxsize=64)
        cancellation = threading.Event()
        consumer_overloaded = threading.Event()
        active_key = (owner_id, conversation_id, payload["request_id"])
        with self._active_lock:
            if active_key in self._active_generations:
                return await self._respond(send, 409, {"error": "generation_already_active"})
            self._active_generations[active_key] = cancellation
        sentinel = object()

        def publish(event):
            def enqueue():
                if consumer_overloaded.is_set():
                    return
                if events.full():
                    # Backpressure is a cancellation condition: do not keep
                    # spending provider tokens after the client cannot keep up.
                    consumer_overloaded.set()
                    cancellation.set()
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
                    task_result_id=payload.get("task_result_id"),
                    # Release answer text only in the terminal result, alongside
                    # the verification metadata bound to the persisted message.
                    # Separate delta frames could be consumed without provenance.
                    cancellation_requested=cancellation.is_set,
                )
                terminal_status = result.get("status")
                terminal_event = (
                    terminal_status if terminal_status in {"completed", "failed", "cancelled"}
                    else "failed"
                )
                publish({"type": terminal_event, "result": result})
            except TaskResultContextError:
                publish({"type": "error", "error": "task_result_unavailable"})
            except ConversationNotFound:
                publish({"type": "error", "error": "not_found"})
            except ConversationConflict:
                publish({"type": "error", "error": "conversation_conflict"})
            except Exception:
                publish({"type": "error", "error": "internal_error"})
            finally:
                with self._active_lock:
                    self._active_generations.pop(active_key, None)
                def finish_stream():
                    # A terminal sentinel must always fit, even if a future
                    # producer path bypasses the normal backpressure guard.
                    if events.full():
                        while not events.empty():
                            try:
                                events.get_nowait()
                            except asyncio.QueueEmpty:
                                break
                    events.put_nowait(sentinel)
                loop.call_soon_threadsafe(finish_stream)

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
        except asyncio.CancelledError:
            # ASGI servers may cancel the request task during shutdown. The
            # asyncio.to_thread wrapper can be cancelled while its worker thread
            # keeps running, so signal cooperative cancellation and retain the
            # request until that thread has actually finished its cleanup.
            cancellation.set()
            try:
                await asyncio.shield(worker)
            finally:
                raise
        except Exception:
            cancellation.set()
            # A disconnected client must not turn the worker into an unobserved task.
            await worker
            raise
        finally:
            # The ASGI request task itself may be cancelled during server
            # shutdown or transport teardown, without receive() ever yielding
            # http.disconnect. Signal the synchronous generation worker in
            # every abnormal exit path so it can stop between provider/tool
            # operations and release its durable generation lease.
            if not worker.done():
                cancellation.set()
            disconnect_watcher.cancel()
            try:
                await disconnect_watcher
            except asyncio.CancelledError:
                pass

    async def _principal(self, scope):
        raw_header = single_authorization_header(scope)
        if raw_header is None:
            return None, None
        authorization = raw_header.decode("latin-1")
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
        def reject_duplicate_keys(pairs):
            value = {}
            for key, item in pairs:
                if key in value:
                    raise ValueError("duplicate JSON object key")
                value[key] = item
            return value

        try:
            value = json.loads(
                chunks.decode("utf-8") or "{}",
                object_pairs_hook=reject_duplicate_keys,
            )
        except (UnicodeDecodeError, ValueError):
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
