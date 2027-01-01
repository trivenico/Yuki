"""One owner-scoped local application runtime for Brain and persistent chat.

The Brain owns the provider manager. Conversation turns resolve the active
provider through that manager, so an operator-approved provider switch applies
to subsequent turns without creating a second provider lifecycle. Chat tools
remain deny-all; specialist tasks retain their separate approval boundary.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from core.agent_execution_loop import AgentExecutionLoop
from core.authorization import Principal
from core.conversation_application_runtime import (
    ConversationApplicationRuntime,
    build_conversation_application_runtime,
)
from core.guarded_tool_runtime import GuardedToolRuntime
from core.local_brain_application_runtime import (
    LocalBrainApplicationRuntime,
    build_local_brain_application_runtime,
)
from core.local_cli_runtime import build_local_memory_service
from core.local_owner_identity import load_or_create_local_owner_id
from core.owner_memory_service import OwnerMemoryService
from core.resource_lifecycle import ResourceLifecycle
from core.structured_tool_protocol import StructuredToolProtocol
from providers.agent_adapter import ProviderAgentAdapter


class _DenyAllApplicationTools:
    """A model response cannot implicitly execute a local tool."""

    def authorize_tool(self, name: str) -> bool:
        return False


class _ManagedProviderModel:
    """Resolve the active provider for every model call, not just at startup."""

    def __init__(self, provider_manager: Any) -> None:
        if not callable(getattr(provider_manager, "current_provider", None)):
            raise TypeError("provider_manager must expose current_provider().")
        self._provider_manager = provider_manager

    def __call__(self, *, messages, tools, tool_choice="auto"):
        provider = self._provider_manager.current_provider()
        return ProviderAgentAdapter(provider)(
            messages=messages, tools=tools, tool_choice=tool_choice,
        )


class YukiApplicationRuntime:
    """Own Brain, persistent conversations and owner-consented memory."""

    def __init__(
        self,
        brain_runtime: LocalBrainApplicationRuntime,
        conversation_runtime: ConversationApplicationRuntime,
        memory_service: OwnerMemoryService,
        agent_loop: AgentExecutionLoop,
    ) -> None:
        if not isinstance(brain_runtime, LocalBrainApplicationRuntime):
            raise TypeError("brain_runtime must be a LocalBrainApplicationRuntime.")
        if not isinstance(conversation_runtime, ConversationApplicationRuntime):
            raise TypeError("conversation_runtime must be a ConversationApplicationRuntime.")
        if not isinstance(memory_service, OwnerMemoryService):
            raise TypeError("memory_service must be an OwnerMemoryService.")
        if not isinstance(agent_loop, AgentExecutionLoop):
            raise TypeError("agent_loop must be an AgentExecutionLoop.")
        self.brain_runtime = brain_runtime
        self.conversation_runtime = conversation_runtime
        self.memory_service = memory_service
        self.agent_loop = agent_loop
        # ResourceLifecycle closes in reverse construction order: the
        # conversation store first, then the Brain-owned provider and workers.
        self._lifecycle = ResourceLifecycle(
            (brain_runtime, conversation_runtime), stop_on_error=True,
        )

    @property
    def brain(self):
        return self.brain_runtime.brain

    @property
    def workers(self):
        return self.brain_runtime.workers

    @property
    def provider(self):
        return self.brain_runtime.provider

    @property
    def conversations(self):
        return self.conversation_runtime.conversations

    @property
    def owner_id(self) -> str:
        owner_id = self.conversation_runtime.owner_id
        if not isinstance(owner_id, str) or not owner_id:
            raise RuntimeError("local_conversation_owner_unavailable")
        return owner_id

    @property
    def closed(self) -> bool:
        return self._lifecycle.closed

    def close(self) -> None:
        """Close the conversation borrower before releasing the provider owner."""
        self._lifecycle.close()


def build_yuki_application_runtime(
    config: dict[str, Any] | None = None,
    *,
    memory_service_factory: Callable[[dict[str, Any], str], OwnerMemoryService] | None = None,
    brain_runtime_factory: Callable[..., LocalBrainApplicationRuntime] = build_local_brain_application_runtime,
    conversation_runtime_factory: Callable[..., ConversationApplicationRuntime] = build_conversation_application_runtime,
    cloud_authorization_gateway: Any | None = None,
    cloud_principal: Any | None = None,
    cloud_policy_revision: str | None = None,
) -> YukiApplicationRuntime:
    """Compose the local Brain and durable chat around one provider lifecycle."""
    from core.config import load_config

    resolved = load_config() if config is None else config
    if not isinstance(resolved, dict):
        raise TypeError("config must be a dictionary.")
    workspace_value = resolved.get("workspace")
    if not isinstance(workspace_value, (str, Path)) or not str(workspace_value).strip():
        raise ValueError("workspace must be a non-empty path.")
    max_turns = resolved.get("max_agent_steps", 8)
    if type(max_turns) is not int or not 1 <= max_turns <= 10:
        raise ValueError("max_agent_steps must be an integer from 1 to 10.")
    if memory_service_factory is not None and not callable(memory_service_factory):
        raise TypeError("memory_service_factory must be callable.")
    cloud_auth = (
        cloud_authorization_gateway, cloud_principal, cloud_policy_revision,
    )
    if any(value is not None for value in cloud_auth) and not all(
        value is not None for value in cloud_auth
    ):
        raise TypeError(
            "cloud authorization requires gateway, principal and policy revision together."
        )
    if cloud_authorization_gateway is not None and not callable(
        getattr(cloud_authorization_gateway, "require", None)
    ):
        raise TypeError("cloud_authorization_gateway must expose require().")
    if cloud_principal is not None and not isinstance(cloud_principal, Principal):
        raise TypeError("cloud_principal must be an authenticated Principal.")
    if cloud_policy_revision is not None and (
        not isinstance(cloud_policy_revision, str)
        or not cloud_policy_revision.strip()
        or cloud_policy_revision != cloud_policy_revision.strip()
        or len(cloud_policy_revision) > 128
    ):
        raise ValueError("cloud_policy_revision must be bounded, trimmed text.")

    workspace = Path(workspace_value).expanduser().resolve()
    # Normalize once so Brain, owner identity and encrypted memory all share
    # the same workspace even when the user's config used a relative path.
    resolved = dict(resolved)
    resolved["workspace"] = str(workspace)
    brain_kwargs = {}
    if cloud_authorization_gateway is not None:
        brain_kwargs = {
            "cloud_authorization_gateway": cloud_authorization_gateway,
            "cloud_principal": cloud_principal,
            "cloud_policy_revision": cloud_policy_revision,
        }
    # Resolve the trusted local owner before composing Brain so specialist
    # task ownership and persistent conversations share one stable identity.
    owner_id = load_or_create_local_owner_id(workspace)
    brain_kwargs["owner_actor_id"] = owner_id
    brain_runtime = brain_runtime_factory(
        resolved, workspace=workspace, **brain_kwargs,
    )
    conversation_runtime = None
    try:
        memory_service = (
            memory_service_factory(resolved, owner_id)
            if memory_service_factory is not None
            else build_local_memory_service(resolved, owner_id)
        )
        if not isinstance(memory_service, OwnerMemoryService):
            raise TypeError("memory_service_factory must return an OwnerMemoryService.")

        model = _ManagedProviderModel(brain_runtime.provider_runtime.manager)
        protocol = StructuredToolProtocol(
            GuardedToolRuntime({}, _DenyAllApplicationTools()),
        )
        agent_loop = AgentExecutionLoop(
            model, protocol,
            max_model_turns=max_turns,
            max_tool_calls=1,
            max_duration_seconds=120,
        )
        conversation_runtime = conversation_runtime_factory(
            resolved,
            agent_loop=agent_loop,
            owner_id=owner_id,
            memory_for_owner=memory_service.context_for_owner,
        )
        return YukiApplicationRuntime(
            brain_runtime, conversation_runtime, memory_service, agent_loop,
        )
    except BaseException as startup_error:
        # Do not close the provider while a conversation store borrower is
        # still live. Preserve the startup error and make cleanup failure clear.
        if conversation_runtime is not None:
            try:
                conversation_runtime.close()
            except Exception as cleanup_error:
                raise RuntimeError(
                    "Yuki startup failed and conversation cleanup failed; "
                    "the Brain provider was retained for safe recovery."
                ) from cleanup_error
        try:
            brain_runtime.close()
        except Exception as cleanup_error:
            raise startup_error from cleanup_error
        raise



def handle_local_memory_command(
    runtime: YukiApplicationRuntime,
    command: str,
    *,
    input_fn=input,
    output_fn=print,
) -> bool:
    """Handle explicit, owner-scoped memory-context consent commands.

    Enabling requires a second direct confirmation. Disabling immediately
    revokes future retrieval; it does not erase saved notes.
    """
    if not isinstance(command, str) or not command.strip().startswith("/memory context"):
        return False
    parts = command.strip().split()
    if len(parts) != 3 or parts[:2] != ["/memory", "context"] or parts[2] not in {
        "status", "enable", "disable",
    }:
        output_fn("Usage: /memory context status|enable|disable")
        return True

    from types import SimpleNamespace

    owner = SimpleNamespace(user_id=runtime.owner_id)
    try:
        if parts[2] == "status":
            enabled = runtime.memory_service.status(owner)["enabled"]
            output_fn("Yuki memory context: " + ("enabled" if enabled else "disabled"))
        elif parts[2] == "enable":
            try:
                confirmation = input_fn(
                    "Enable saved-memory retrieval in future chat turns? [y/N] "
                )
            except (EOFError, KeyboardInterrupt):
                confirmation = ""
            if not isinstance(confirmation, str) or confirmation.strip().casefold() not in {
                "y", "yes",
            }:
                output_fn("Yuki memory context remains unchanged.")
                return True
            runtime.memory_service.set_enabled(owner, True)
            output_fn("Yuki memory context enabled. Existing notes were not changed.")
        else:
            runtime.memory_service.set_enabled(owner, False)
            output_fn("Yuki memory context disabled. Saved notes were retained.")
    except (PermissionError, RuntimeError, ValueError, OSError) as exc:
        output_fn("Yuki memory consent change failed safely (" + type(exc).__name__ + ").")
    return True


def run_local_chat() -> int:
    """Run the persistent, owner-scoped chat surface from the canonical launcher."""
    from uuid import uuid4

    runtime = build_yuki_application_runtime()
    try:
        conversation = runtime.conversations.create(owner_id=runtime.owner_id)
        print("Yuki: Hai! I’m here. Talk to me naturally, or use /memory context status|enable|disable to manage memory. /quit exits.")
        while True:
            try:
                user_text = input("You: ")
            except (EOFError, KeyboardInterrupt):
                print()
                break
            if not user_text.strip():
                continue
            if handle_local_memory_command(runtime, user_text):
                continue
            if user_text.strip().casefold() in {"/quit", "/exit"}:
                break
            result = runtime.conversations.reply(
                owner_id=runtime.owner_id,
                conversation_id=conversation["conversation_id"],
                user_text=user_text,
                request_id=uuid4().hex,
                expected_version=conversation["version"],
                tools=[],
            )
            conversation["version"] = result["version"]
            print("Yuki: " + result["answer"])
    finally:
        runtime.close()
    return 0


__all__ = ["YukiApplicationRuntime", "build_yuki_application_runtime", "handle_local_memory_command", "run_local_chat"]
