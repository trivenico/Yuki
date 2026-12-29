"""Application service joining persisted conversations to the guarded agent loop.

The service accepts an authenticated owner_id from its caller. It never derives
identity from request payloads and never constructs an unguarded tool runtime.
"""
from __future__ import annotations

import threading
import uuid
from typing import Any, Sequence

from core.agent_execution_loop import AgentExecutionLoop
from core.conversation_store import (
    AccountErasureInProgress, ConversationConflict, ConversationStore,
)
from core.owner_erasure_fence import OwnerErasureTombstoned
from companion.persona import DEFAULT_PERSONA, Persona
from core.role_engine import RoleEngine
from core.memory_context import MemoryContextError, build_memory_context_system_text


class _GenerationLeaseLost(ConversationConflict):
    """Raised when this worker can no longer prove exclusive generation ownership."""


class _GenerationLeaseHeartbeat:
    """Renew a live conversation lease while synchronous model work is running."""

    def __init__(self, store, *, owner_id, conversation_id, lease_token,
                 ttl_seconds: int, interval_seconds: float):
        self.store = store
        self.owner_id = owner_id
        self.conversation_id = conversation_id
        self.lease_token = lease_token
        self.ttl_seconds = ttl_seconds
        self.interval_seconds = interval_seconds
        self._stop = threading.Event()
        self.lost = threading.Event()
        self._thread = threading.Thread(target=self._run, name="yuki-lease-heartbeat", daemon=True)

    def start(self):
        self._thread.start()

    def _run(self):
        while not self._stop.wait(self.interval_seconds):
            try:
                renewed = self.store.renew_generation_lease(
                    owner_id=self.owner_id, conversation_id=self.conversation_id,
                    lease_token=self.lease_token, ttl_seconds=self.ttl_seconds,
                )
            except Exception:
                self.lost.set()
                return
            if renewed is None:
                self.lost.set()
                return

    def stop(self):
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join()


class ConversationService:
    """Synchronous conversation orchestration for a single application worker.

    A process-local lock avoids duplicate work inside one instance; a database
    lease additionally coordinates independent service instances sharing storage.
    """

    def __init__(self, store: ConversationStore, agent_loop: AgentExecutionLoop, *, agent_loop_for_owner=None, memory_for_owner=None, persona: Persona = DEFAULT_PERSONA, role_engine: RoleEngine | None = None, lease_ttl_seconds: int = 180, lease_renew_interval_seconds: float = 60.0):
        if not isinstance(store, ConversationStore):
            raise TypeError("store must be a ConversationStore.")
        if not isinstance(agent_loop, AgentExecutionLoop):
            raise TypeError("agent_loop must be an AgentExecutionLoop.")
        if agent_loop_for_owner is not None and not callable(agent_loop_for_owner):
            raise TypeError("agent_loop_for_owner must be callable.")
        self.store = store
        if not isinstance(persona, Persona):
            raise TypeError("persona must be a Persona instance.")
        if role_engine is not None and not isinstance(role_engine, RoleEngine):
            raise TypeError("role_engine must be a RoleEngine instance.")
        if memory_for_owner is not None and not callable(memory_for_owner):
            raise TypeError("memory_for_owner must be callable.")
        self.agent_loop = agent_loop
        self.agent_loop_for_owner = agent_loop_for_owner
        self.memory_for_owner = memory_for_owner
        self.persona = persona
        self.role_engine = role_engine or RoleEngine()
        if type(lease_ttl_seconds) is not int or not 5 <= lease_ttl_seconds <= 3600:
            raise ValueError("lease_ttl_seconds must be an integer from 5 to 3600.")
        if (isinstance(lease_renew_interval_seconds, bool)
                or not isinstance(lease_renew_interval_seconds, (int, float))
                or not 0.01 <= lease_renew_interval_seconds < lease_ttl_seconds):
            raise ValueError("lease_renew_interval_seconds must be positive and less than the lease TTL.")
        self.lease_ttl_seconds = lease_ttl_seconds
        self.lease_renew_interval_seconds = float(lease_renew_interval_seconds)
        self._lock = threading.RLock()

    def set_role(self, name: str) -> dict[str, Any]:
        """Select response guidance only; permissions are unchanged."""
        return self.role_engine.set_role(name)

    def current_role(self) -> dict[str, Any]:
        return self.role_engine.current()

    def available_roles(self) -> list[dict[str, str]]:
        return self.role_engine.available()

    def _system_guidance(self, extra: str | None) -> str:
        guidance = self.persona.system_guidance() + " " + self.role_engine.system_guidance()
        if extra is not None:
            if not isinstance(extra, str) or len(extra) > 8_000:
                raise ValueError("system_text must be text of at most 8000 characters.")
            guidance += "\n\nAdditional trusted application guidance:\n" + extra
        if len(guidance) > 10_000:
            raise ValueError("combined system guidance exceeds the supported limit.")
        return guidance

    def create(self, *, owner_id: str, title: str = "New conversation") -> dict[str, Any]:
        return self.store.create_conversation(owner_id=owner_id, title=title)

    def list(self, *, owner_id: str, limit: int = 50) -> list[dict[str, Any]]:
        return self.store.list_conversations(owner_id=owner_id, limit=limit)

    def history(
        self, *, owner_id: str, conversation_id: str, limit: int = 100,
        after_sequence: int | None = None,
    ) -> list[dict[str, Any]]:
        return self.store.list_messages(
            owner_id=owner_id, conversation_id=conversation_id,
            limit=limit, after_sequence=after_sequence,
        )

    def reply(self, *, owner_id: str, conversation_id: str, user_text: str, request_id: str, expected_version: int, tools: Sequence[dict[str, Any]], system_text: str | None = None, on_text_delta=None, cancellation_requested=None) -> dict[str, Any]:
        system_text = self._system_guidance(system_text)
        token = str(uuid.uuid4())
        self.store.acquire_generation_lease(
            owner_id=owner_id, conversation_id=conversation_id,
            lease_token=token, ttl_seconds=self.lease_ttl_seconds,
        )
        heartbeat = _GenerationLeaseHeartbeat(
            self.store, owner_id=owner_id, conversation_id=conversation_id,
            lease_token=token, ttl_seconds=self.lease_ttl_seconds,
            interval_seconds=self.lease_renew_interval_seconds,
        )
        try:
            heartbeat.start()
        except Exception:
            # A thread-start failure must not strand the lease until its TTL.
            self.store.release_generation_lease(
                owner_id=owner_id, conversation_id=conversation_id, lease_token=token
            )
            raise
        try:
            def cancellation_check():
                if heartbeat.lost.is_set():
                    return True
                # Fail closed if the local owner fence or shared erasure
                # tombstone cannot be checked. This callback is polled by the
                # agent loop and again between individual tool calls.
                try:
                    if self.store.is_owner_work_fenced(owner_id=owner_id):
                        return True
                except Exception:
                    return True
                return cancellation_requested is not None and cancellation_requested()

            result = self._reply_unleased(
                owner_id=owner_id, conversation_id=conversation_id,
                user_text=user_text, request_id=request_id,
                expected_version=expected_version, tools=tools,
                system_text=system_text, on_text_delta=on_text_delta,
                cancellation_requested=cancellation_check,
                lease_lost=heartbeat.lost, lease_token=token,
            )
            return result
        finally:
            heartbeat.stop()
            self.store.release_generation_lease(
                owner_id=owner_id, conversation_id=conversation_id, lease_token=token
            )

    def _reply_unleased(
        self, *, owner_id: str, conversation_id: str, user_text: str,
        request_id: str, expected_version: int,
        tools: Sequence[dict[str, Any]], system_text: str | None = None,
        on_text_delta=None, cancellation_requested=None, lease_lost=None, lease_token=None,
    ) -> dict[str, Any]:
        if not isinstance(request_id, str) or not request_id.strip() or len(request_id) > 160:
            raise ValueError("request_id must be non-empty text of at most 160 characters.")
        if type(expected_version) is not int or expected_version < 0:
            raise ValueError("expected_version must be a non-negative integer.")
        if not isinstance(user_text, str) or not user_text.strip() or len(user_text) > 20_000:
            raise ValueError("user_text must be non-empty text of at most 20000 characters.")
        if not isinstance(tools, (list, tuple)) or len(tools) > 32:
            raise ValueError("tools must contain at most 32 definitions.")

        with self._lock:
            starting_version = self.store.get_conversation(
                owner_id=owner_id, conversation_id=conversation_id
            )["version"]
            recovered_request_ids = set()
            # Reconcile durable running records before accepting retries. Never
            # re-execute a model/tool sequence after a process crash: side effects
            # may already have happened before the crash.
            pending = self.store.list_interrupted_generations(
                owner_id=owner_id, conversation_id=conversation_id, limit=100
            )
            for generation in pending:
                recovered_request_ids.add(generation["request_id"])
                conversation_now = self.store.get_conversation(
                    owner_id=owner_id, conversation_id=conversation_id
                )
                messages_now = self.store.list_messages(
                    owner_id=owner_id, conversation_id=conversation_id, limit=200
                )
                user_message = next(
                    (item for item in messages_now if item["message_id"] == generation["user_message_id"]),
                    None,
                )
                following = self.store.list_messages(
                    owner_id=owner_id, conversation_id=conversation_id,
                    after_sequence=user_message["sequence"] if user_message else 0,
                    limit=1,
                ) if user_message else []
                if following and following[0]["role"] == "assistant":
                    self.store.finish_generation(
                        owner_id=owner_id, conversation_id=conversation_id,
                        request_id=generation["request_id"], status="completed",
                    )
                elif user_message is not None:
                    self.store.append_message(
                        owner_id=owner_id, conversation_id=conversation_id,
                        role="assistant",
                        content="This response was interrupted before completion. Please submit a new request; Yuki will not automatically repeat potentially side-effecting actions.",
                        idempotency_key="assistant:" + generation["request_id"],
                        expected_version=conversation_now["version"],
                    )
                    self.store.finish_generation(
                        owner_id=owner_id, conversation_id=conversation_id,
                        request_id=generation["request_id"], status="interrupted",
                    )
            # Check ownership and stale versions before invoking a model.
            conversation = self.store.get_conversation(
                owner_id=owner_id, conversation_id=conversation_id
            )
            if (recovered_request_ids and request_id not in recovered_request_ids
                    and expected_version == starting_version):
                # Recovery appended the missing assistant turn. Advance this new
                # request's optimistic version by exactly those reconciled writes.
                expected_version = conversation["version"]
            existing_messages = self.store.list_messages(
                owner_id=owner_id, conversation_id=conversation_id, limit=200
            )
            if conversation["version"] != expected_version:
                # A retry with the same request ID is allowed to retrieve its
                # already persisted answer; all other stale writes fail closed.
                duplicate = self.store.append_message(
                    owner_id=owner_id, conversation_id=conversation_id,
                    role="user", content=user_text, idempotency_key=request_id,
                    expected_version=expected_version,
                )
                if duplicate["created"]:
                    raise ConversationConflict("conversation version changed.")
                return self._replay_or_conflict(
                    owner_id=owner_id, conversation_id=conversation_id,
                    user_message=duplicate["message"],
                )

            if existing_messages and existing_messages[-1]["role"] == "user":
                raise ConversationConflict(
                    "the previous turn has no persisted assistant response; reconcile it before sending another."
                )

            # Resolve the owner-specific model only after ownership, version,
            # interrupted-generation and idempotent-replay checks have passed.
            # Replays and rejected requests must not construct provider clients.
            agent_loop = self.agent_loop
            if self.agent_loop_for_owner is not None:
                agent_loop = self.agent_loop_for_owner(owner_id)
                if not isinstance(agent_loop, AgentExecutionLoop):
                    raise TypeError("agent_loop_for_owner must return an AgentExecutionLoop.")

            # Resolve consented memory only after owner, version, replay and model checks.
            # Rejected requests and idempotent replays never touch the memory backend.
            memory = None
            memory_text = None
            base_system_text = system_text
            if self.memory_for_owner is not None:
                memory = self.memory_for_owner(owner_id)
                memory_text = build_memory_context_system_text(memory, user_text)
                # Validate the exact composed prompt before persisting the user
                # turn. The execution loop enforces this same 10,000-character
                # ceiling; checking here prevents a failed turn being committed
                # when individually valid guidance and memory exceed it together.
                if memory_text is not None:
                    combined_length = len(base_system_text or "") + 2 + len(memory_text)
                    if combined_length > 10_000:
                        raise MemoryContextError(
                            "Consented memory exceeds the remaining system-context budget; "
                            "no model request was sent."
                        )

            user_result = self.store.append_message(
                owner_id=owner_id, conversation_id=conversation_id,
                role="user", content=user_text, idempotency_key=request_id,
                expected_version=expected_version, generation_request_id=request_id,
            )
            if not user_result["created"]:
                return self._replay_or_conflict(
                    owner_id=owner_id, conversation_id=conversation_id,
                    user_message=user_result["message"],
                )

            history = [
                {"role": item["role"], "content": item["content"]}
                for item in existing_messages[-126:]
            ]
            status, answer, model_turns, tool_calls = "completed", "", 0, 0
            self.store.update_generation_checkpoint(
                owner_id=owner_id, conversation_id=conversation_id,
                request_id=request_id, checkpoint={"phase": "model_running"},
            )
            try:
                kwargs = {"tools": list(tools), "history": history}
                # Hold the owner memory lifecycle read guard through model
                # execution. This linearizes consent revocation and erasure
                # against dispatch: an in-flight consented turn may finish,
                # but no later turn can dispatch stale memory after revocation.
                from contextlib import nullcontext
                guard_factory = getattr(memory, "context_guard", None)
                # Missing lifecycle support must never grant permission to send
                # a previously retrieved memory snapshot to the model.
                guard = guard_factory() if callable(guard_factory) else nullcontext(False)
                with guard as memory_enabled:
                    request_system_text = base_system_text
                    if memory_enabled and memory_text is not None:
                        request_system_text = (
                            (request_system_text + "\n\n" if request_system_text else "")
                            + memory_text
                        )
                    if request_system_text is not None:
                        kwargs["system_text"] = request_system_text
                    result = agent_loop.run(user_text, on_text_delta=on_text_delta, cancellation_requested=cancellation_requested, **kwargs)
                # Erasure must drain active generations without writing another
                # user-visible assistant turn after the owner fence is raised.
                try:
                    owner_fenced = self.store.is_owner_work_fenced(owner_id=owner_id)
                except Exception:
                    owner_fenced = True
                if owner_fenced:
                    self.store.finish_generation(
                        owner_id=owner_id, conversation_id=conversation_id,
                        request_id=request_id, status="cancelled",
                    )
                    return {
                        "conversation_id": conversation_id,
                        "status": "cancelled",
                        "answer": "",
                        "version": user_result["version"],
                        "model_turns": result.model_turns,
                        "tool_calls": result.tool_calls,
                        "replayed": False,
                    }
                if lease_lost is not None and lease_lost.is_set():
                    raise _GenerationLeaseLost("conversation generation lease was lost; result was not persisted.")
                status = result.status
                model_turns = result.model_turns
                tool_calls = result.tool_calls
                if result.status == "completed":
                    answer = result.text
                elif result.status == "cancelled":
                    answer = "Generation was stopped at your request."
                else:
                    answer = (
                        "I couldn't complete that request within the current execution limits. "
                        "Please try a smaller or more specific request."
                    )
            except _GenerationLeaseLost:
                raise
            except Exception:
                status = "failed"
                answer = "I couldn't complete that request because the AI service or a guarded operation failed."

            try:
                assistant_result = self.store.append_message(
                    owner_id=owner_id, conversation_id=conversation_id,
                    role="assistant", content=answer,
                    idempotency_key=f"assistant:{request_id}",
                    expected_version=user_result["version"], lease_token=lease_token,
                )
            except (AccountErasureInProgress, OwnerErasureTombstoned):
                # Close the race where erasure is fenced after the last poll
                # but before the transactional assistant-message write.
                self.store.finish_generation(
                    owner_id=owner_id, conversation_id=conversation_id,
                    request_id=request_id, status="cancelled",
                )
                return {
                    "conversation_id": conversation_id,
                    "status": "cancelled",
                    "answer": "",
                    "version": user_result["version"],
                    "model_turns": model_turns,
                    "tool_calls": tool_calls,
                    "replayed": False,
                }
            self.store.finish_generation(
                owner_id=owner_id, conversation_id=conversation_id,
                request_id=request_id,
                status=status if status in {"completed", "failed", "cancelled"} else "failed",
            )
            return {
                "conversation_id": conversation_id,
                "status": status,
                "answer": assistant_result["message"]["content"],
                "version": assistant_result["version"],
                "model_turns": model_turns,
                "tool_calls": tool_calls,
                "replayed": False,
            }

    def _replay_or_conflict(self, *, owner_id: str, conversation_id: str, user_message: dict):
        following = self.store.list_messages(
            owner_id=owner_id, conversation_id=conversation_id,
            after_sequence=user_message["sequence"], limit=1,
        )
        if following and following[0]["role"] == "assistant":
            return {
                "conversation_id": conversation_id,
                "status": "replayed",
                "answer": following[0]["content"],
                "version": self.store.get_conversation(
                    owner_id=owner_id, conversation_id=conversation_id
                )["version"],
                "model_turns": 0,
                "tool_calls": 0,
                "replayed": True,
            }
        raise ConversationConflict(
            "this request was already recorded but has no completed assistant response."
        )
