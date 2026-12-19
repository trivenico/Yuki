"""Application-level composition shared by Yuki's local CLI surfaces.

The canonical main.py launcher selects a surface; this runtime composes the
local Brain and persistent conversation services behind that surface. The
Brain runtime owns the provider. Conversation generation borrows that provider
and owns only its conversation store, preventing duplicate provider lifetimes.
"""
from __future__ import annotations

from pathlib import Path
import uuid
import hashlib
from typing import Any, Callable

from companion.memory import MemoryConsentStore, OwnerMemoryContextFactory
from core.agent_execution_loop import AgentExecutionLoop
from core.approved_skill_runtime import ApprovedSkillRuntime
from core.approved_skill_wiring import SkillApprovalStore
from core.approval_audit import SQLiteApprovalAuditLog
from core.conversation_application_runtime import (
    ConversationApplicationRuntime,
    build_conversation_application_runtime,
)
from core.guarded_tool_runtime import GuardedToolRuntime
from core.local_brain_application_runtime import (
    LocalBrainApplicationRuntime,
    build_local_brain_application_runtime,
)
from core.local_owner_identity import load_or_create_local_owner_id
from core.resource_lifecycle import ResourceLifecycle
from core.structured_tool_protocol import StructuredToolProtocol
from providers.agent_adapter import ProviderAgentAdapter


class _DenyAllApplicationTools:
    """Local conversation chat has no implicit tool execution permissions."""

    def authorize_tool(self, name: str) -> bool:
        return False


class YukiApplicationRuntime:
    """Own the shared local Brain and conversation application services."""

    def __init__(
        self,
        brain_runtime: LocalBrainApplicationRuntime,
        conversation_runtime: ConversationApplicationRuntime,
        memory_consent_store: MemoryConsentStore,
        agent: Any | None = None,
        approved_skill_runtime: ApprovedSkillRuntime | None = None,
        skill_approval_audit: SQLiteApprovalAuditLog | None = None,
        external_skill_catalog: Any | None = None,
    ) -> None:
        if not callable(getattr(brain_runtime, "close", None)):
            raise TypeError("brain_runtime must expose close().")
        if not callable(getattr(conversation_runtime, "close", None)):
            raise TypeError("conversation_runtime must expose close().")
        if not isinstance(memory_consent_store, MemoryConsentStore):
            raise TypeError("memory_consent_store must be a MemoryConsentStore.")
        self.brain_runtime = brain_runtime
        self.conversation_runtime = conversation_runtime
        self.memory_consent_store = memory_consent_store
        self.agent = agent
        self.approved_skill_runtime = approved_skill_runtime
        self.skill_approval_audit = skill_approval_audit
        self.external_skill_catalog = external_skill_catalog
        # Constructed in this order; close conversation storage before releasing
        # the provider borrowed by its model adapter.
        # Conversation storage borrows the Brain-owned provider. If closing the
        # conversation store fails, retain the provider so shutdown can be retried
        # without leaving a live borrower pointing at a closed provider.
        self._lifecycle = ResourceLifecycle(
            (brain_runtime, conversation_runtime), stop_on_error=True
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
        """Close conversation storage, then the shared provider/Brain runtime."""
        self._lifecycle.close()


def build_yuki_application_runtime(
    config: dict[str, Any] | None = None,
    *,
    include_skills: bool = False,
    skill_approver: Callable[[Any], bool] | None = None,
) -> YukiApplicationRuntime:
    """Build the shared runtime; optional skills remain explicitly approval-gated."""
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

    workspace = Path(workspace_value).expanduser()
    workspace.mkdir(parents=True, exist_ok=True)
    brain_runtime = build_local_brain_application_runtime(resolved, workspace=workspace)
    conversation_runtime = None
    try:
        owner_id = load_or_create_local_owner_id(workspace)
        provider_adapter = ProviderAgentAdapter(brain_runtime.provider)
        guarded_tools = GuardedToolRuntime({}, _DenyAllApplicationTools())
        protocol = StructuredToolProtocol(guarded_tools)
        agent_loop = AgentExecutionLoop(
            provider_adapter,
            protocol,
            stream_model=(
                provider_adapter.stream_model
                if callable(getattr(brain_runtime.provider, "generate_chat_stream", None))
                else None
            ),
            max_model_turns=max_turns,
            max_tool_calls=1,
            max_duration_seconds=120,
        )
        agent = None
        approved_skill_runtime = None
        skill_approval_audit = None
        external_skill_catalog = None
        if include_skills:
            # Import the full skill catalog only for surfaces that explicitly need it.
            # A missing approver intentionally creates a fail-closed PermissionGate.
            from core.agent import YukiCoreAgent
            from core.permissions import PermissionGate
            from skills.registry import SkillRegistry
            from core.external_skill_catalog import ExternalSkillCatalog

            registry = SkillRegistry.defaults(
                workspace,
                gmail_enabled=bool(resolved.get("gmail_enabled", False)),
                gmail_credentials=workspace / "google_oauth_client.json",
                gmail_token=workspace / "google_token.json",
                web_allowed_hosts=resolved.get("web_allowed_hosts", ()),
                plugin_discovery_enabled=bool(resolved.get("plugin_discovery_enabled", False)),
                trusted_plugin_modules=resolved.get("trusted_plugin_modules"),
                github_allowed_roots=resolved.get("github_allowed_roots", ()),
                mcp_servers=resolved.get("mcp_servers", ()),
            )
            external_skill_catalog = ExternalSkillCatalog(workspace / "external_skill_catalog")
            # Persistent manifest approval and invocation audit are composed only
            # for the explicitly enabled interactive skill surface. Discovery
            # remains metadata-only; trusted instances must be supplied separately.
            approval_store = SkillApprovalStore(workspace / "skill-approvals.sqlite3")
            skill_approval_audit = SQLiteApprovalAuditLog(
                str(workspace / "skill-approval-audit.sqlite3")
            )

            def audit_skill_invocation(skill_name: str, status: str) -> None:
                # Keep the skill identity stable without persisting arguments or
                # potentially sensitive skill names in the metadata-only ledger.
                if not isinstance(skill_name, str) or not skill_name.strip() or len(skill_name) > 128:
                    return
                event_type = "executed" if status == "completed" else (
                    "execution_failed" if status in {"execution_failed", "skill_failed"} else "denied"
                )
                skill_identity = hashlib.sha256(skill_name.encode("utf-8")).hexdigest()
                skill_approval_audit.append(
                    event_type=event_type,
                    pending_id=uuid.uuid4().hex,
                    actor=owner_id,
                    skill_id="skill:" + skill_identity,
                )

            approved_skill_runtime = ApprovedSkillRuntime(
                registry,
                approval_store,
                audit=audit_skill_invocation,
                trusted_builtin_instances=registry.trusted_builtin_instances,
            )
            agent = YukiCoreAgent(
                registry=registry,
                permission_gate=PermissionGate(skill_approver),
                approved_skill_runtime=approved_skill_runtime,
            )
        consent_store = MemoryConsentStore(workspace / "memory-consent.json")
        memory_for_owner = OwnerMemoryContextFactory(
            workspace / "owner-memory",
            consent_for_owner=consent_store.is_enabled,
        )
        conversation_runtime = build_conversation_application_runtime(
            resolved,
            agent_loop=agent_loop,
            owner_id=owner_id,
            memory_for_owner=memory_for_owner,
        )
        return YukiApplicationRuntime(
            brain_runtime, conversation_runtime, consent_store, agent=agent,
            approved_skill_runtime=approved_skill_runtime,
            skill_approval_audit=skill_approval_audit,
            external_skill_catalog=external_skill_catalog,
        )
    except Exception:
        # The conversation runtime borrows the Brain-owned provider. If it was
        # created before a later composition step failed, release that borrower
        # before closing the provider. If borrower cleanup fails, deliberately
        # retain the provider rather than leave a live borrower with a dead client.
        if conversation_runtime is not None:
            try:
                conversation_runtime.close()
            except Exception as cleanup_error:
                raise RuntimeError(
                    "Yuki startup failed and conversation cleanup failed; "
                    "the shared provider was retained for safe recovery."
                ) from cleanup_error
        try:
            brain_runtime.close()
        except Exception:
            pass
        raise
