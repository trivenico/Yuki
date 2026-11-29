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
from typing import Any, Callable

from core.auth import AuthenticationError, BuiltInAuthService
from core.conversation_service import ConversationService
from core.conversation_store import (
    ConversationConflict,
    ConversationNotFound,
    ConversationError,
)

_MAX_BODY_BYTES = 24_000
_BODY_READ_TIMEOUT_SECONDS = 30.0


class RequestBodyTimeout(TimeoutError):
    """Raised when an HTTP request body is not completed within its deadline."""


class SyncWorkCapacityExhausted(RuntimeError):
    """Raised instead of adding more work to the shared executor queue."""

_CONVERSATION_ID = re.compile(r"^[A-Za-z0-9-]{16,64}$")


def _unique_json_object(pairs):
    """Reject duplicate keys at every object depth instead of silently taking the last."""
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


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
        self._active_lock = threading.Lock()
        # ConversationService serializes its generation critical section per
        # instance. Reject excess API work before submitting it to asyncio's
        # shared executor, rather than queueing unbounded worker/heartbeat tasks.
        self._generation_slot = threading.BoundedSemaphore(1)
        # Bound ordinary synchronous API offloads before they enter the pool.
        self._sync_work_slot = threading.BoundedSemaphore(8)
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
                    issued = await self._run_sync(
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
                await self._run_sync(self.auth.revoke_session, token)
                return await self._respond(send, 200, {"logged_out": True})

            user, _ = await self._principal(scope)
            if user is None:
                return await self._respond(send, 401, {"error": "authentication_required"})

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
                items = await self._run_sync(
                    self.conversations.list, owner_id=user.user_id, limit=50
                )
                return await self._respond(send, 200, {"conversations": items})

            if method == "POST" and path == "/v1/conversations":
                payload = await self._body(receive)
                if set(payload) - {"title"}:
                    return await self._respond(send, 400, {"error": "invalid_request"})
                conversation = await self._run_sync(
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
                await self._run_sync(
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
                messages = await self._run_sync(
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
                if not self._generation_slot.acquire(blocking=False):
                    return await self._respond(send, 429, {"error": "generation_capacity_exhausted"})
                active_key = (user.user_id, match.group(1), payload["request_id"])
                cancellation = threading.Event()
                with self._active_lock:
                    already_active = active_key in self._active_generations
                    if not already_active:
                        self._active_generations[active_key] = cancellation
                if already_active:
                    self._generation_slot.release()
                    return await self._respond(send, 409, {"error": "generation_already_active"})
                worker = None
                disconnect_watcher = None
                try:
                    # Task creation is inside the cleanup scope: even a scheduling
                    # failure must retire the active reservation and admission slot.
                    worker = asyncio.create_task(asyncio.to_thread(
                        self.conversations.reply,
                        owner_id=user.user_id,
                        conversation_id=match.group(1),
                        user_text=payload["content"],
                        request_id=payload["request_id"],
                        expected_version=payload["expected_version"],
                        tools=tools,
                        cancellation_requested=cancellation.is_set,
                    ))

                    async def watch_disconnect():
                        while True:
                            incoming = await receive()
                            if incoming.get("type") == "http.disconnect":
                                cancellation.set()
                                return

                    disconnect_watcher = asyncio.create_task(watch_disconnect())
                    done, _ = await asyncio.wait(
                        {worker, disconnect_watcher},
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    if disconnect_watcher in done and not worker.done():
                        cancellation.set()
                        # The synchronous worker must finish before releasing generation admission.
                        try:
                            await asyncio.shield(worker)
                        except Exception:
                            pass
                        return
                    result = await asyncio.shield(worker)
                    return await self._respond(send, 200, result)
                except asyncio.CancelledError:
                    cancellation.set()
                    if worker is not None:
                        try:
                            await asyncio.shield(worker)
                        except Exception:
                            pass
                    raise
                except BaseException:
                    # If watcher creation or setup fails after the worker starts,
                    # signal cancellation and retain the slot until its thread exits.
                    cancellation.set()
                    if worker is not None and not worker.done():
                        try:
                            await asyncio.shield(worker)
                        except Exception:
                            pass
                    raise
                finally:
                    if disconnect_watcher is not None:
                        disconnect_watcher.cancel()
                        try:
                            await disconnect_watcher
                        except asyncio.CancelledError:
                            pass
                        except Exception:
                            # Receive failures are also a disconnect boundary.
                            pass
                    with self._active_lock:
                        if self._active_generations.get(active_key) is cancellation:
                            self._active_generations.pop(active_key, None)
                    self._generation_slot.release()

            return await self._respond(send, 404, {"error": "not_found"})
        except ConversationNotFound:
            return await self._respond(send, 404, {"error": "not_found"})
        except ConversationConflict:
            return await self._respond(send, 409, {"error": "conversation_conflict"})
        except RequestBodyTimeout:
            return await self._respond(send, 408, {"error": "request_body_timeout"})
        except SyncWorkCapacityExhausted:
            return await self._respond(send, 503, {"error": "server_busy"})
        except (ValueError, ConversationError):
            return await self._respond(send, 400, {"error": "invalid_request"})
        except Exception:
            # Never leak credentials, provider output, SQL, or internal traces.
            return await self._respond(send, 500, {"error": "internal_error"})

    async def _stream_reply(self, send, *, receive, owner_id, conversation_id, payload, tools):
        """Admit one generation before allocating executor/heartbeat work."""
        if not self._generation_slot.acquire(blocking=False):
            return await self._respond(send, 429, {"error": "generation_capacity_exhausted"})
        try:
            return await self._stream_reply_admitted(
                send, receive=receive, owner_id=owner_id,
                conversation_id=conversation_id, payload=payload, tools=tools,
            )
        finally:
            self._generation_slot.release()

    async def _stream_reply_admitted(self, send, *, receive, owner_id, conversation_id, payload, tools):
        """Run admitted synchronous generation off-loop and emit bounded SSE events."""
        loop = asyncio.get_running_loop()
        events = asyncio.Queue(maxsize=64)
        cancellation = threading.Event()
        active_key = (owner_id, conversation_id, payload["request_id"])
        with self._active_lock:
            if active_key in self._active_generations:
                return await self._respond(send, 409, {"error": "generation_already_active"})
            self._active_generations[active_key] = cancellation
        sentinel = object()
        completion_tasks = []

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
                # Preserve queued terminal events while waiting for room.
                # The response handler owns this task and cancels it if the
                # client disconnects before the queue can accept the sentinel.
                def finish_stream():
                    completion_tasks.append(asyncio.create_task(events.put(sentinel)))
                loop.call_soon_threadsafe(finish_stream)

        try:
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
        except BaseException:
            # No worker was started, so retire the reservation immediately.
            # This includes ASGI send failures and task cancellation.
            with self._active_lock:
                if self._active_generations.get(active_key) is cancellation:
                    self._active_generations.pop(active_key, None)
            raise
        worker = asyncio.create_task(asyncio.to_thread(run))
        async def watch_disconnect():
            try:
                while True:
                    incoming = await receive()
                    if incoming.get("type") == "http.disconnect":
                        cancellation.set()
                        return
            except asyncio.CancelledError:
                raise
            except Exception:
                # ASGI transport receive failures are also a cancellation
                # boundary; never leave generation running without a client.
                cancellation.set()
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
            cancellation.set()
            # Task cancellation does not terminate asyncio.to_thread's thread.
            # Wait for it before _stream_reply releases the generation slot.
            try:
                await asyncio.shield(worker)
            except Exception:
                pass
            raise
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
            for completion_task in completion_tasks:
                if not completion_task.done():
                    completion_task.cancel()
            if completion_tasks:
                await asyncio.gather(*completion_tasks, return_exceptions=True)

    async def _run_sync(self, function, /, *args, **kwargs):
        """Run bounded synchronous API work without growing executor backlog."""
        if not self._sync_work_slot.acquire(blocking=False):
            raise SyncWorkCapacityExhausted("synchronous API work capacity exhausted")
        worker = asyncio.create_task(asyncio.to_thread(function, *args, **kwargs))
        try:
            # Shield the executor future: cancelling the HTTP task cannot stop
            # its worker thread, so retain admission until that thread finishes.
            return await asyncio.shield(worker)
        except asyncio.CancelledError:
            try:
                await asyncio.shield(worker)
            except Exception:
                # Consume worker failure while preserving caller cancellation.
                pass
            raise
        finally:
            self._sync_work_slot.release()

    async def _principal(self, scope):
        authorization_values = [
            value for key, value in scope.get("headers", [])
            if isinstance(key, bytes) and key.lower() == b"authorization"
            and isinstance(value, bytes)
        ]
        # ASGI preserves repeated fields. Never let ordering decide which
        # credential is authenticated when intermediaries may parse them
        # differently. No Authorization field remains valid for public routes.
        if len(authorization_values) > 1:
            return None, None
        authorization = (
            authorization_values[0].decode("latin-1") if authorization_values else ""
        )
        scheme, separator, token = authorization.partition(" ")
        if not separator or scheme.lower() != "bearer" or not token or len(token) > 256:
            return None, None
        user = await self._run_sync(self.auth.resolve_session, token)
        return user, token if user is not None else None

    @staticmethod
    async def _body(receive):
        chunks = bytearray()
        loop = asyncio.get_running_loop()
        deadline = loop.time() + _BODY_READ_TIMEOUT_SECONDS
        while True:
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise RequestBodyTimeout("request body read deadline exceeded")
            try:
                event = await asyncio.wait_for(receive(), timeout=remaining)
            except asyncio.TimeoutError:
                raise RequestBodyTimeout("request body read deadline exceeded") from None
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
            value = json.loads(
                chunks.decode("utf-8") or "{}",
                object_pairs_hook=_unique_json_object,
            )
        except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
            # Deeply nested but byte-bounded JSON can exceed the decoder's
            # recursion limit. Treat it as malformed input, not a server error.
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
