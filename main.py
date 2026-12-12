"""Integrated guarded Yuki runtime. Optional capabilities require separate dependencies and opt-in."""
import atexit
import getpass
import hmac
import json
import os
import re
from datetime import datetime, timezone
import uuid
from pathlib import Path
import shlex

from companion import DEFAULT_PERSONA
from companion.memory import MemoryStore
from companion.proactive import ReminderQueue
from companion.evolution import DailyEvolutionCycle
from core.agent import YukiCoreAgent
from core.config import load_config
from core.permissions import ApprovalRequest, PermissionGate
from core.planner import Planner
from core.executive import ExecutivePlanner
from core.vector_memory import VectorMemory
from defense.firewall import FirewallManager, FirewallError
from defense.ids import PortScanDetector, PacketSniffer, IDSError
from hackback.exploit_runner import ExploitRunner
from hackback.recon import NmapRecon, ReconError
from hackback.sandbox import DockerSandbox, SandboxError
from knowledge.indexer import KnowledgeIndexer
from skills.registry import SkillRegistry
from voice.stt import FasterWhisperSTT, STTError
from voice.tts import LocalTTS, TTSError
from voice.wakeword import WakeWordDetector, WakeWordError
from voice.speaker_verification import SpeakerVerifier, SpeakerVerificationError
from providers.factory import create_provider
from providers.semantic_verifier import IndependentSemanticVerifier
from providers.hybrid import HybridProvider
from yuki_agent import YukiAgent
from core.readiness import build_readiness_report
from core.brain_status import build_brain_status
from core.brain_dependencies import build_brain_dependency_audit
from core.integration_status import build_integration_report
from automation.capability_catalog import CAPABILITIES, search_capabilities, catalog_summary
from automation.agent_catalog_status import build_agent_catalog_status
from core.resilience import ResilienceMonitor
from core.self_healing import SelfHealingEngine
from core.recovery_audit import RecoveryAuditLog
from automation.local_worker_runtime import build_local_worker_runtime
from automation.agent_coordinator import SpecialistAgent
from core.local_cli_runtime import build_local_conversation_runtime
from core.local_task_runtime import build_local_task_execution_runtime
from core.terminal_output import sanitize_terminal_text
from core.task_event_archive_worker import TaskEventArchiveWorker
from core.task_event_checkpoint_archive import TaskEventCheckpointArchiver
from core.task_event_checkpoint_archive import (
    ImmutableTaskEventArchive, TaskEventCheckpointSigner, TaskEventCheckpointVerifier,
)
from yuki_agent_runtime import TaskStore


def build_task_event_archive_worker(
    task_runtime, *, signer: TaskEventCheckpointSigner,
    verifier: TaskEventCheckpointVerifier, archive: ImmutableTaskEventArchive,
    batch_size: int = 50, idle_interval_seconds: float = 2.0,
    start: bool = False,
) -> TaskEventArchiveWorker:
    """Compose the optional signed-event archive worker from host-owned adapters.

    Construction is inert by default. The host must explicitly opt in to start;
    the worker is then registered for shutdown before task-runtime cleanup.
    """
    store = getattr(task_runtime, "task_store", None)
    if not isinstance(store, TaskStore):
        raise ValueError("durable_task_runtime_required_for_event_archive")
    archiver = TaskEventCheckpointArchiver(
        store=store, signer=signer, verifier=verifier, archive=archive,
    )
    worker = TaskEventArchiveWorker(
        archiver, batch_size=batch_size, idle_interval_seconds=idle_interval_seconds,
    )
    if type(start) is not bool:
        raise TypeError("task_event_archive_start_flag_must_be_boolean")
    if start:
        # Install the runtime guard before the thread can begin using the store.
        _register_runtime_worker_guard(task_runtime, worker)
        worker.start()
        # Registered after the composition-root cleanup hook, so LIFO shutdown
        # stops this worker before any task-store cleanup hook can run.
        atexit.register(worker.stop, timeout_seconds=30.0)
    return worker


def build_configured_task_event_archive_worker(
    task_runtime, config, *, signer=None, verifier=None, archive=None,
) -> TaskEventArchiveWorker | None:
    """Build and start archival only when explicitly enabled and fully provisioned.

    The host owns all adapters and their credentials. This function never creates
    keys, discovers providers, or starts an archive worker during ordinary startup.
    """
    if not isinstance(config, dict):
        raise TypeError("task_event_archive_config_must_be_mapping")
    enabled = config.get("task_event_archive_enabled", False)
    if type(enabled) is not bool:
        raise ValueError("task_event_archive_enabled_must_be_boolean")
    if not enabled:
        return None
    if signer is None or verifier is None or archive is None:
        raise RuntimeError("task_event_archive_enabled_but_trusted_adapters_missing")
    retention_days = config.get("task_event_archive_retention_days", 365)
    batch_size = config.get("task_event_archive_batch_size", 50)
    poll_interval = config.get("task_event_archive_poll_interval_seconds", 2.0)
    if type(retention_days) is not int or not 1 <= retention_days <= 36500:
        raise ValueError("task_event_archive_retention_days_invalid")
    if type(batch_size) is not int or not 1 <= batch_size <= 500:
        raise ValueError("task_event_archive_batch_size_invalid")
    if (isinstance(poll_interval, bool) or not isinstance(poll_interval, (int, float))
            or not 0.1 <= poll_interval <= 3600):
        raise ValueError("task_event_archive_poll_interval_seconds_invalid")
    store = getattr(task_runtime, "task_store", None)
    if not isinstance(store, TaskStore):
        raise ValueError("durable_task_runtime_required_for_event_archive")
    # Validate retention before starting the thread; the lower-level archiver
    # accepts this setting directly and keeps its default otherwise.
    archiver = TaskEventCheckpointArchiver(
        store=store, signer=signer, verifier=verifier, archive=archive,
        retention_days=retention_days,
    )
    worker = TaskEventArchiveWorker(
        archiver, batch_size=batch_size, idle_interval_seconds=float(poll_interval),
    )
    # Register shutdown ownership before the worker can touch the task store.
    _register_runtime_worker_guard(task_runtime, worker)
    worker.start()
    atexit.register(worker.stop, timeout_seconds=30.0)
    return worker


def _ask_approval(request):
    print("\nPermission request")
    print(f"  Action: {request.action}\n  Reason: {request.reason}\n  Risk: {request.risk}")
    try:
        return input("Approve this single action? [y/N] ").strip().lower() == "y"
    except (EOFError, KeyboardInterrupt):
        return False


def _confirm(action, reason, risk="medium"):
    return _ask_approval(ApprovalRequest(action=action, reason=reason, risk=risk))


def _configured_specialist_handler_roles():
    """Load bounded host-owned aliases to built-in, side-effect-free handlers."""
    raw = os.environ.get("YUKI_SPECIALIST_HANDLER_BINDINGS", "")
    if not raw:
        return {}
    if len(raw) > 8_000:
        print("Yuki > Specialist handler bindings ignored: configuration exceeds size limit.")
        return {}
    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate specialist binding key")
            result[key] = value
        return result

    try:
        parsed = json.loads(raw, object_pairs_hook=unique_object)
    except (TypeError, ValueError):
        print("Yuki > Specialist handler bindings ignored: invalid or duplicate-key JSON.")
        return {}
    allowed_roles = {"research", "coding", "testing", "reporting"}
    if (not isinstance(parsed, dict) or len(parsed) > 32
            or any(
                not isinstance(agent_id, str)
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}", agent_id)
                or not isinstance(role, str)
                or role not in allowed_roles
                for agent_id, role in parsed.items()
            )):
        print("Yuki > Specialist handler bindings ignored: expected at most 32 agent-ID to built-in-role entries.")
        return {}
    return dict(parsed)


def _authenticate_specialist_reviewer():
    """Authenticate a separately configured local reviewer without echoing its token."""
    reviewer_id = os.environ.get("YUKI_SPECIALIST_REVIEWER_ID", "").strip()
    expected_token = os.environ.get("YUKI_SPECIALIST_REVIEWER_TOKEN", "")
    if not reviewer_id or len(reviewer_id) > 200 or not 32 <= len(expected_token) <= 4096:
        raise PermissionError("A distinct reviewer ID and 32-character reviewer token must be configured.")
    supplied = getpass.getpass("Specialist reviewer token: ")
    if not hmac.compare_digest(supplied.encode("utf-8"), expected_token.encode("utf-8")):
        raise PermissionError("Reviewer authentication failed.")
    return reviewer_id, supplied



_CLOSED_PROVIDERS = []
_CLOSED_SEMANTIC_VERIFIERS = []
_PROVIDER_WORKER_GUARDS = {}
_PROVIDER_RUNTIME_GUARDS = {}


def _register_provider_worker_guard(provider, controller):
    """Keep a shared provider alive while a supervised worker can still use it."""
    if provider is not None and controller is not None:
        _PROVIDER_WORKER_GUARDS.setdefault(id(provider), []).append(controller)


def _runtime_resource_is_closed(runtime):
    """Read lifecycle state from the supported runtime contracts."""
    try:
        closed = getattr(runtime, "closed", None)
        if isinstance(closed, bool):
            return closed
        health = runtime.health
    except Exception:
        return False
    return isinstance(health, dict) and health.get("status") == "closed"


def _register_provider_runtime_guard(provider, runtime):
    """Keep a shared provider alive until every dependent runtime closes."""
    if provider is not None and runtime is not None:
        _PROVIDER_RUNTIME_GUARDS.setdefault(id(provider), []).append(
            lambda _runtime=runtime: _runtime_resource_is_closed(_runtime)
        )


def _close_provider_safely(provider):
    """Release the composition-root provider only after dependent workers stop."""
    if provider is None or any(closed is provider for closed in _CLOSED_PROVIDERS):
        return
    controllers = _PROVIDER_WORKER_GUARDS.get(id(provider), ())
    for controller in controllers:
        try:
            if controller.status().get("thread_alive"):
                print("Yuki > Provider cleanup deferred: a dependent worker is still running.")
                return
        except Exception:
            print("Yuki > Provider cleanup deferred: worker state could not be confirmed.")
            return
    for runtime_closed in _PROVIDER_RUNTIME_GUARDS.get(id(provider), ()):
        try:
            if runtime_closed() is not True:
                print("Yuki > Provider cleanup deferred: a dependent runtime is not confirmed closed.")
                return
        except Exception:
            print("Yuki > Provider cleanup deferred: dependent runtime state could not be confirmed.")
            return
    close = getattr(provider, "close", None)
    if callable(close):
        try:
            close()
        except Exception:
            print("Yuki > Provider cleanup could not complete cleanly.")
            return
    _CLOSED_PROVIDERS.append(provider)


def _build_managed_yuki_agent(provider_factory):
    """Acquire and register the provider before validating the agent adapter."""
    provider = provider_factory()
    try:
        atexit.register(_close_provider_safely, provider)
    except Exception:
        _close_provider_safely(provider)
        raise
    try:
        return YukiAgent(provider)
    except Exception:
        # Embedded hosts may continue running after composition fails.
        _close_provider_safely(provider)
        raise


def _close_semantic_verifier_resources(semantic_verifier, verifier_provider):
    """Close the verifier first, then retry its provider if adapter cleanup fails."""
    if semantic_verifier is not None and any(
        closed is semantic_verifier for closed in _CLOSED_SEMANTIC_VERIFIERS
    ):
        return True
    if semantic_verifier is not None:
        try:
            semantic_verifier.close()
            _CLOSED_SEMANTIC_VERIFIERS.append(semantic_verifier)
            return True
        except Exception:
            print("Yuki > Independent verifier cleanup could not complete cleanly; retrying provider cleanup.")
    if verifier_provider is None:
        return False
    _close_provider_safely(verifier_provider)
    return any(closed is verifier_provider for closed in _CLOSED_PROVIDERS)


def _reply_to_brain(conversation_runtime, prompt):
    """Send a normal user message through the persistent, fail-closed Brain chat."""
    if conversation_runtime is None:
        print("Yuki > Durable Brain chat is unavailable; check provider and local storage configuration.")
        return
    try:
        owner_id = conversation_runtime.owner_id
        conversations = conversation_runtime.conversations
        items = conversations.list(owner_id=owner_id, limit=1)
        current = items[0] if items else conversations.create(owner_id=owner_id)
        current = conversations.store.get_conversation(
            owner_id=owner_id, conversation_id=current["conversation_id"],
        )
        result = conversations.reply(
            owner_id=owner_id,
            conversation_id=current["conversation_id"],
            user_text=prompt,
            request_id=uuid.uuid4().hex,
            expected_version=current["version"],
            tools=[],
        )
        print("Yuki > " + sanitize_terminal_text(result.get("answer", "")))
        verification = result.get("verification")
        if isinstance(verification, dict):
            print(sanitize_terminal_text(
                "Yuki > Verification provenance: "
                f"citation_integrity={verification.get('citation_integrity', 'not_run')}; "
                f"independent_verifier={verification.get('independent_verifier', 'not_run')}; "
                f"semantic_entailment={verification.get('semantic_entailment', 'not_proven')}; "
                f"reason={verification.get('reason', 'unknown')}"
            ))
        else:
            print("Yuki > Verification provenance unavailable; no verification claim is made.")
        print(f"Yuki > Conversation status: {result.get('status', 'unknown')}")
    except Exception as exc:
        print(f"Yuki > Brain conversation failed safely ({type(exc).__name__}).")


def _run_executive_plan(task_runtime, conversation_runtime, executive_planner, goal, searchable_memory, indexer, workspace):
    """Submit and execute a local evidence-only plan after two explicit approvals.

    Only explicitly indexed workspace files are eligible as research evidence.
    Retrieval is performed by the local host and copied into a bounded,
    owner/session-bound task context; workers never browse or read files.
    """
    if task_runtime is None or conversation_runtime is None:
        print("Yuki > Executive plan execution requires the durable Brain and task runtimes.")
        return
    if not isinstance(goal, str) or not goal.strip() or len(goal) > 2000:
        print("Yuki > Provide a non-empty goal of at most 2000 characters.")
        return
    try:
        if task_runtime.task_orchestrator is None:
            print("Yuki > No trusted task-plan handler registry is configured.")
            return
        owner_id = conversation_runtime.owner_id
        conversations = conversation_runtime.conversations
        items = conversations.list(owner_id=owner_id, limit=1)
        current = items[0] if items else conversations.create(owner_id=owner_id)
        session_id = current["conversation_id"]
        evidence = indexer.retrieve_evidence(goal, workspace=workspace)
        print(f"Yuki > Approved local knowledge evidence selected: {len(evidence)} item(s).")
        proposal = executive_planner.propose(goal)
        print(f"Yuki > Proposed plan: {proposal.proposal_digest}")
        for item in proposal.tasks:
            print(sanitize_terminal_text(f"- {item.task.task_id}: {item.task.description}"))
        task = executive_planner.submit_proposal_for_approval(
            proposal,
            task_execution_runtime=task_runtime,
            actor_id=owner_id,
            session_id=session_id,
            idempotency_key="local-executive:" + uuid.uuid4().hex,
            authorize=lambda actor, action, digest: _confirm(
                action, f"Submit this exact Executive Planner proposal ({digest})?", "medium",
            ),
            task_context={"evidence": evidence},
            max_attempts=1,
        )
        task_id = task["id"]
        print(f"Yuki > Durable plan queued: {task_id}")
        if not _confirm(
            "agent_task:execute",
            "Execute the approved local evidence-only plan? It uses supplied evidence only and has no external tools.",
            "medium",
        ):
            print("Yuki > Plan remains queued and unapproved.")
            return
        task_runtime.task_store.approve_owner_task(
            task_id, owner_id=owner_id, session_id=session_id,
            task_type=task_runtime.agent_task_type,
        )
        outcome = task_runtime.run_once(owner_id=owner_id, session_id=session_id)
        persisted = task_runtime.task_store.get_for_owner(
            task_id, owner_id=owner_id, session_id=session_id,
            task_type=task_runtime.agent_task_type,
        )
        if outcome is None or outcome.get("task_id") != task_id:
            print("Yuki > Plan is approved and queued; no matching task was processed.")
            return
        status = persisted.get("status", outcome.get("status", "unknown")) if persisted else outcome.get("status", "unknown")
        print(f"Yuki > Executive plan status: {status}")
        result = persisted.get("result") if persisted else None
        if isinstance(result, dict):
            records = result.get("step_result_records", {})
            if isinstance(records, dict):
                for step_id, record in records.items():
                    value = record.get("result") if isinstance(record, dict) else None
                    output = value.get("output") if isinstance(value, dict) else None
                    if isinstance(output, str):
                        print(sanitize_terminal_text(
                            f"Yuki > Executive plan step output (execution-recorded, not independently semantically verified) — {step_id}:\n{output}"
                        ))
    except Exception as exc:
        print(f"Yuki > Executive plan failed safely ({type(exc).__name__}).")

def _run_durable_task(task_runtime, conversation_runtime, goal):
    """Queue, explicitly approve, and execute one owner-scoped model-only task."""
    if task_runtime is None or conversation_runtime is None:
        print("Yuki > Durable task execution requires both Brain chat and task runtime.")
        return
    if not isinstance(goal, str) or not goal.strip() or len(goal) > 4000:
        print("Yuki > Provide a task goal of at most 4000 characters.")
        return
    try:
        owner_id = conversation_runtime.owner_id
        conversations = conversation_runtime.conversations
        items = conversations.list(owner_id=owner_id, limit=1)
        current = items[0] if items else conversations.create(owner_id=owner_id)
        session_id = current["conversation_id"]
        task = task_runtime.task_store.submit(
            task_runtime.agent_task_type,
            {"user_text": goal.strip(), "history": []},
            idempotency_key="local-cli:" + uuid.uuid4().hex,
            approval_required=True,
            owner_id=owner_id,
            session_id=session_id,
            max_attempts=1,
        )
        task_id = task["id"]
        print(f"Yuki > Durable task queued: {task_id}")
        if not _confirm("agent_task:execute", "Run this model-only durable task? No tools are enabled in this runtime.", "medium"):
            print("Yuki > Task remains queued and unapproved.")
            return
        task_runtime.task_store.approve_owner_task(
            task_id, owner_id=owner_id, session_id=session_id,
            task_type=task_runtime.agent_task_type,
        )
        outcome = task_runtime.run_once(owner_id=owner_id, session_id=session_id)
        persisted = task_runtime.task_store.get_for_owner(
            task_id, owner_id=owner_id, session_id=session_id,
            task_type=task_runtime.agent_task_type,
        )
        if outcome is None or outcome.get("task_id") != task_id:
            print("Yuki > Your task is approved and queued; another earlier task was selected or no claim was available.")
            return
        status = persisted.get("status", outcome.get("status", "unknown")) if persisted else outcome.get("status", "unknown")
        print(f"Yuki > Durable task status: {status}")
        result = persisted.get("result") if persisted else None
        if isinstance(result, dict) and isinstance(result.get("text"), str):
            print(
                "Yuki > Durable task output (execution-recorded, not independently semantically verified): "
                + sanitize_terminal_text(result["text"])
            )
        elif status == "failed":
            print("Yuki > The task failed. Inspect its durable status and recovery record before retrying.")
        elif status == "queued":
            print("Yuki > The task is awaiting a separate tool approval or further processing.")
    except Exception as exc:
        print(f"Yuki > Durable task request failed safely ({type(exc).__name__}).")


def build_agent(config):
    workspace = Path(config["workspace"]).expanduser()
    workspace.mkdir(parents=True, exist_ok=True)
    registry = SkillRegistry.defaults(
        workspace, gmail_enabled=config["gmail_enabled"],
        gmail_credentials=workspace / "google_oauth_client.json",
        gmail_token=workspace / "google_token.json",
        web_allowed_hosts=config["web_allowed_hosts"],
        plugin_discovery_enabled=config["plugin_discovery_enabled"],        trusted_plugin_modules=config["trusted_plugin_modules"],
        github_allowed_roots=config.get("github_allowed_roots", []),
        mcp_servers=config.get("mcp_servers", []),
    )
    return YukiCoreAgent(registry=registry, permission_gate=PermissionGate(_ask_approval))



def _component_is_enabled(component):
    """Report runtime state, never merely the requested configuration value."""
    return getattr(component, "enabled", False) is True


def _build_optional_component(
    name, factory, fallback_factory, *, expected_errors=(ImportError, OSError, ValueError),
):
    """Degrade declared optional setup failures without masking programming bugs."""
    if (
        not isinstance(expected_errors, tuple)
        or not expected_errors
        or any(not isinstance(error, type) or not issubclass(error, BaseException)
               for error in expected_errors)
    ):
        raise TypeError("expected_errors must be a non-empty tuple of exception types.")
    try:
        return factory()
    except expected_errors as exc:
        print(
            "Yuki > Optional {} unavailable ({}); the Brain core will continue."
            .format(name, type(exc).__name__)
        )
        return fallback_factory()


def _build_optional_tts(config):
    """Keep unsupported optional voice backends from blocking Brain startup."""
    try:
        return LocalTTS(
            enabled=config["voice_enabled"],
            rate=config["tts_rate"],
            backend=config["tts_backend"],
            model_path=config["piper_model_path"] or None,
        )
    except (ImportError, OSError, ValueError, TTSError) as exc:
        print(
            "Yuki > Optional TTS unavailable ({}) ; voice output is disabled while Brain chat remains available."
            .format(type(exc).__name__)
        )
        # A known-valid, disabled adapter preserves the CLI voice command
        # contract without pretending the configured backend is available.
        return LocalTTS(enabled=False, rate=config["tts_rate"], backend="piper")


def print_help():
    print("""Yuki guarded core
  /help                          Show commands
  /brain                         Show composed Brain subsystem status
  /brain dependencies            Audit actual provider/runtime dependency wiring
  /task-runtime                  Show durable task worker status
  /task-run-once                 Process at most one already-approved durable task
  /task-durable GOAL             Queue and approve a durable model-only task
  /plan GOAL                     Inspect a bounded Executive Planner proposal (no dispatch)
  /plan-run GOAL                 Execute a reviewed plan with separate explicit approvals
  /chat MESSAGE                  Send a message to persistent Brain chat
  /ask PROMPT                    Send a message through verified Brain chat
  /status                        Show capability status
  /readiness                     Detect runtime and local model readiness
  /integrations                  Inventory composed, disabled, and missing integrations
  /agents [QUERY]                Discover specialist roles and registry status
  /agents health                 Show persisted supervised-worker heartbeats
  /agents provider-health        Show provider probe and circuit-breaker state
  /agents provider-probe         Explicitly probe configured specialist providers
  /agents worker start|stop|status Manage the explicit local worker lifecycle
  /agents register ID CAPABILITY Register a metadata-only specialist role
  /agents manifest submit ID VERSION CAPABILITY Submit a versioned specialist manifest
  /agents manifest list [STATE]  List pending, approved, or revoked manifests
  /agents manifest review ID VERSION DIGEST approve|reject  Separate reviewer approval
  /agents manifest audit ID VERSION | /agents revoke ID VERSION DIGEST  Show manifest governance audit history
  /agents activate ID VERSION DIGEST  Activate an approved host-bound specialist
  /agents deactivate ID           Deactivate a dynamic specialist
  /agents enable ID              Enable a registered specialist for future routing
  /agents disable ID             Disable a registered specialist for future routing
  /health                        Run read-only core health checks
  /recovery actions               List approved recovery handlers
  /recovery run NAME | REASON     Request approval for a recovery handler
  /skills                        List registered skills
  /task GOAL                      Queue a durable model-only task; explicit approval required
  /ask-cloud TASK | PROMPT       Disabled: direct cloud answers bypass Brain verification
  /skill NAME [ARG]              Request one registered skill
  /plan GOAL                     Inspect an Executive Planner proposal (no dispatch)
  /plan-basic GOAL                Propose a basic local-memory-informed plan
  /memory add TEXT               Save a local note (approval required)
  /memory list | /memory search QUERY
  /memory delete ID | /memory clear
  /knowledge status | /knowledge index RELATIVE_PATH\n  /knowledge remove RELATIVE_PATH\n  /knowledge reconcile | /knowledge recover
  /reminder add ISO_DATETIME | TEXT
  /reminders | /reminders due
  /evolution status | /evolution record CATEGORY | SUMMARY
  /evolution run | /evolution review PROPOSAL_ID accept|reject
  /voice status
  /voice record SECONDS          Explicitly record and transcribe short audio
  /voice speak TEXT
  /voice transcribe AUDIO_PATH
  /voice wakeword status         Show custom detector readiness, no background listener
  /voice speaker-check PATH      Currently fails closed without a verified model
  /security status
  /security recon PRIVATE_IP     Authorized limited Nmap scan
  /sandbox status
  /sandbox run IMAGE@sha256:DIGEST | PROGRAM ARGS
  /defense status
  /defense sniff                 Bounded packet capture; alert only
  /defense block IP              Requires approval; dry-run by default
  /defense remove RULE_ID        Remove a Yuki-created rule (approval required)
  /metasploit status             Execution is not implemented
  /dashboard                     Open optional Textual supervision dashboard
  /quit

No model-directed tool execution or autonomous project editing is enabled. AI answers do not execute tools.
""")



_CLOSED_RUNTIME_OBJECTS = []
_RUNTIME_WORKER_GUARDS = {}


def _register_runtime_worker_guard(runtime, controller):
    """Associate a runtime with workers that may still be using its resources."""
    if runtime is not None and controller is not None:
        _RUNTIME_WORKER_GUARDS.setdefault(id(runtime), []).append(controller)


def _controller_thread_alive(controller):
    try:
        return controller.status().get("thread_alive") is True
    except Exception:
        try:
            return controller.health().thread_alive is True
        except Exception:
            return True


def _worker_shutdown_confirmed(runtime):
    for controller in _RUNTIME_WORKER_GUARDS.get(id(runtime), ()):
        if _controller_thread_alive(controller):
            return False
    return True


def _shutdown_cli_resources(
    local_workers, task_runtime, conversation_runtime, provider, *,
    semantic_verifier=None, verifier_provider=None, timeout_seconds=30.0,
):
    """Stop all registered runtime workers before closing dependent resources."""
    controllers = []
    for runtime in (task_runtime, conversation_runtime):
        if runtime is None:
            continue
        for controller in _RUNTIME_WORKER_GUARDS.get(id(runtime), ()):
            if all(controller is not existing for existing in controllers):
                controllers.append(controller)
    if local_workers is not None:
        controller = local_workers.controller
        if all(controller is not existing for existing in controllers):
            controllers.append(controller)
    worker_stopped = True
    for controller in controllers:
        try:
            stopped = bool(controller.stop(timeout_seconds=timeout_seconds))
        except Exception:
            stopped = False
        if not stopped:
            worker_stopped = False
            break
        if not worker_stopped:
            print(
                "Yuki > Worker shutdown could not be confirmed; dependent runtime "
                "and provider cleanup will remain deferred."
            )
    if worker_stopped:
        _close_runtime_resources(task_runtime, conversation_runtime)
    else:
        print("Yuki > Runtime cleanup deferred until worker shutdown is confirmed.")
    # The verifier owns an independent provider/client and must be released
    # synchronously on rollback, before the shared answer provider.
    _close_semantic_verifier_resources(semantic_verifier, verifier_provider)
    if worker_stopped:
        _close_provider_safely(provider)
    else:
        print("Yuki > Provider cleanup deferred until dependent worker shutdown is confirmed.")
    return worker_stopped


def _close_runtime_resources(task_runtime=None, conversation_runtime=None):
    """Close durable runtimes only after every registered dependent worker stops."""
    for label, runtime in (("durable task runtime", task_runtime), ("durable conversation storage", conversation_runtime)):
        if runtime is None or any(closed is runtime for closed in _CLOSED_RUNTIME_OBJECTS):
            continue
        if not _worker_shutdown_confirmed(runtime):
            print(f"Yuki > {label} cleanup deferred while a dependent worker is active or unconfirmed.")
            continue
        close = getattr(runtime, "close", None)
        if not callable(close):
            continue
        # Record only successful closes so a later atexit pass can retry.
        try:
            close()
        except Exception:
            print(f"Yuki > {label} could not close cleanly.")
        else:
            _CLOSED_RUNTIME_OBJECTS.append(runtime)

_BRAIN_CORE_DEPENDENCY_KEYS = frozenset({
    "answer_evidence_validation",
    "conversation_provider",
    "task_orchestrator",
    "task_plan_registry",
    "task_provider",
    "task_tool_protocol",
    "task_store",
    "task_audit_recovery",
    "executive_planner",
    "knowledge_memory",
    "workspace_knowledge_chat",
    "recovery_approval_gate",
    "recovery_audit_sink",
})


def _assert_brain_core_dependencies_connected(audit, *, require_semantic_verifier=False):
    """Stop CLI startup when a required Brain edge is missing or disconnected.

    Optional specialist workers, memory, voice, and semantic verification do
    not block ordinary Brain chat unless the operator requires verification.
    """
    if not isinstance(audit, dict) or not isinstance(audit.get("checks"), list):
        raise RuntimeError("Yuki Brain dependency audit is unavailable; refusing degraded startup.")
    required = set(_BRAIN_CORE_DEPENDENCY_KEYS)
    if require_semantic_verifier:
        required.update({"semantic_claim_verification", "semantic_verification_audit"})
    statuses = {
        item.get("key"): item.get("status")
        for item in audit["checks"] if isinstance(item, dict)
    }
    disconnected = sorted(
        key for key in required if statuses.get(key) != "connected"
    )
    if disconnected:
        raise RuntimeError(
            "Yuki Brain core composition is incomplete; refusing startup. "
            "Disconnected dependencies: " + ", ".join(disconnected)
        )


def main():
    require_semantic_verifier_raw = os.environ.get("YUKI_REQUIRE_SEMANTIC_VERIFIER", "false").strip().lower()
    if require_semantic_verifier_raw not in {"true", "false"}:
        raise RuntimeError("YUKI_REQUIRE_SEMANTIC_VERIFIER must be exactly 'true' or 'false'.")
    require_semantic_verifier = require_semantic_verifier_raw == "true"
    config = load_config()
    workspace = Path(config["workspace"])
    workspace.mkdir(parents=True, exist_ok=True)
    agent = build_agent(config)
    # Register immediately after acquisition, before adapter validation.
    ai = _build_managed_yuki_agent(lambda: create_provider(config))
    # A semantic verifier is optional and disabled unless an operator
    # explicitly configures a separate provider and model identity.
    semantic_verifier = None
    verifier_provider = None

    def _close_verifier_resources():
        """Retry cleanup for the optional verifier or its partially built provider."""
        _close_semantic_verifier_resources(semantic_verifier, verifier_provider)

    atexit.register(_close_verifier_resources)
    verifier_provider_name = os.environ.get("YUKI_VERIFIER_PROVIDER", "").strip().lower()
    verifier_model = os.environ.get("YUKI_VERIFIER_MODEL", "").strip()
    if verifier_provider_name or verifier_model:
        try:
            if not verifier_provider_name or not verifier_model:
                raise ValueError("both YUKI_VERIFIER_PROVIDER and YUKI_VERIFIER_MODEL are required")
            if verifier_provider_name not in {"openai", "ollama"}:
                raise ValueError("YUKI_VERIFIER_PROVIDER must be openai or ollama")
            verifier_env = dict(os.environ)
            verifier_env["YUKI_OPENAI_MODEL"] = verifier_model
            verifier_env["YUKI_OLLAMA_MODEL"] = verifier_model
            verifier_config = dict(config)
            verifier_config["provider"] = verifier_provider_name
            if os.environ.get("YUKI_VERIFIER_BASE_URL"):
                if verifier_provider_name == "openai":
                    verifier_env["YUKI_OPENAI_BASE_URL"] = os.environ["YUKI_VERIFIER_BASE_URL"]
                else:
                    verifier_config["ollama_base_url"] = os.environ["YUKI_VERIFIER_BASE_URL"]
            verifier_provider = create_provider(verifier_config, environ=verifier_env)
            semantic_verifier = IndependentSemanticVerifier(
                verifier_provider, answer_provider=ai.provider,
            )
            print("Yuki > Independent semantic verifier configured.")
        except Exception as exc:
            if verifier_provider is not None:
                _close_provider_safely(verifier_provider)
            # Keep the handle until process shutdown so a failed close can retry.
            print(f"Yuki > Independent semantic verifier unavailable ({type(exc).__name__}); verification remains disabled.")
    if require_semantic_verifier and semantic_verifier is None:
        _close_provider_safely(ai.provider)
        raise RuntimeError(
            "YUKI_REQUIRE_SEMANTIC_VERIFIER=true but an independent verifier "
            "could not be configured; refusing to start without semantic verification."
        )
    # Compose the durable Brain conversation loop around the same configured
    # answer provider. The local CLI tool policy remains deny-all.
    conversation_runtime = None
    try:
        conversation_runtime = build_local_conversation_runtime(
            config, provider_factory=lambda _config: ai.provider,
            semantic_verifier=semantic_verifier,
        )
    except Exception as exc:
        _close_semantic_verifier_resources(semantic_verifier, verifier_provider)
        _close_provider_safely(ai.provider)
        raise RuntimeError(
            f"Required Yuki Brain conversation runtime could not be composed ({type(exc).__name__}); refusing degraded startup."
        ) from exc
    # Provider closure must follow successful conversation-runtime shutdown;
    # a failed close leaves its provider alive for the registered atexit retry.
    _register_provider_runtime_guard(ai.provider, conversation_runtime)
    # Register conversation cleanup before optional worker composition can fail.
    atexit.register(_close_runtime_resources, None, conversation_runtime)
    # Specialist workers are an optional capability: a storage/provider setup
    # failure must not prevent the durable conversation loop from starting.
    local_workers = None
    try:
        local_workers = build_local_worker_runtime(
            workspace, ai.provider, health_aware_routing=True,
            trusted_specialist_handler_roles=_configured_specialist_handler_roles(),
            specialist_reviewer_id=os.environ.get("YUKI_SPECIALIST_REVIEWER_ID"),
            specialist_reviewer_token=os.environ.get("YUKI_SPECIALIST_REVIEWER_TOKEN"),
        )
    except Exception as exc:
        print(f"Yuki > Specialist worker runtime unavailable ({type(exc).__name__}); chat and other guarded commands remain available.")
    if local_workers is not None:
        # Register worker ownership immediately: later required-runtime startup
        # can fail while this optional supervisor has already started work.
        _register_provider_worker_guard(ai.provider, local_workers.controller)
        _register_runtime_worker_guard(conversation_runtime, local_workers.controller)
    task_runtime = None
    try:
        task_runtime = build_local_task_execution_runtime(config, ai.provider)
    except Exception as exc:
        worker_stopped = True
        if local_workers is not None:
            try:
                worker_stopped = bool(local_workers.controller.stop(timeout_seconds=5.0))
            except Exception:
                worker_stopped = False
            if not worker_stopped:
                # Partial startup has no unified composition-root hook yet.
                # Register the worker stop before the existing runtime fallback
                # so LIFO shutdown retries the dependency first.
                atexit.register(local_workers.controller.stop, timeout_seconds=30.0)
        _close_semantic_verifier_resources(semantic_verifier, verifier_provider)
        if worker_stopped:
            _close_runtime_resources(None, conversation_runtime)
            _close_provider_safely(ai.provider)
        else:
            print("Yuki > Provider cleanup deferred until dependent worker shutdown is confirmed.")
        raise RuntimeError(
            f"Required Yuki Brain task runtime could not be composed ({type(exc).__name__}); refusing degraded startup."
        ) from exc
    # Register provider ownership for the durable task runtime as well as
    # conversation runtime; both embed adapters over the shared provider.
    _register_provider_runtime_guard(ai.provider, task_runtime)
    # Register the worker dependency as soon as the task runtime is acquired.
    # Later startup/audit failures can then never close it under a live worker.
    if local_workers is not None:
        _register_runtime_worker_guard(task_runtime, local_workers.controller)
    # The conversation runtime already has an earlier fallback registration.
    atexit.register(_close_runtime_resources, task_runtime, None)
    # This final composition-root hook runs first at interpreter shutdown: stop
    # workers, then close task/chat runtimes and their shared provider in order.
    atexit.register(
        _shutdown_cli_resources, local_workers, task_runtime,
        conversation_runtime, ai.provider,
        semantic_verifier=semantic_verifier, verifier_provider=verifier_provider,
    )
    # LIFO shutdown runs this worker retry immediately before the unified
    # composition-root cleanup, so a successful retry is followed by runtime
    # and provider release in the same exit sequence.
    if local_workers is not None:
        atexit.register(local_workers.controller.stop, timeout_seconds=30.0)
    try:
        # The Brain task agent is the handler owned by the durable task runtime;
        # do not expose the legacy direct-provider task agent as a parallel path.
        task_agent = getattr(task_runtime, "agent_handler", None)
        memory_path = workspace / "yuki_memory.json"
        memory = MemoryStore(memory_path)
        searchable_memory = VectorMemory(memory_path)
        indexer = KnowledgeIndexer(searchable_memory)
        if conversation_runtime is not None:
            # The local CLI has one authenticated local owner. Do not expose the
            # workspace index to any other owner if this runtime is reused.
            def retrieve_owner_knowledge(requested_owner, query, *, max_chars):
                if requested_owner != conversation_runtime.owner_id:
                    raise PermissionError("Workspace knowledge is not available to this conversation owner.")
                return indexer.retrieve_context_result(
                    query, workspace=workspace, max_chars=max_chars,
                )

            conversation_runtime.conversations.knowledge_context_for_owner = retrieve_owner_knowledge
            conversation_runtime.conversations.knowledge_indexer = indexer
        planner = Planner(max_steps=config["max_agent_steps"])
        executive_planner = ExecutivePlanner(planner=planner)
        recovery_audit = RecoveryAuditLog(workspace / "recovery_audit.sqlite3")
        recovery = SelfHealingEngine(
            approve=lambda proposal: _confirm(
                "recovery:" + proposal.action, proposal.reason, proposal.risk
            )
        )
        # This first registered handler is intentionally diagnostic-only: it proves
        # the approval path end-to-end without mutating files, services, or settings.
        recovery.register(
            "readiness_refresh",
            lambda: {"ok": isinstance(build_readiness_report().to_dict().get("capabilities"), dict)},
            risk="low",
        )
        reminders = ReminderQueue(workspace / "yuki_reminders.json")
        evolution = DailyEvolutionCycle(workspace)
        tts = _build_optional_tts(config)
        stt = _build_optional_component(
            "speech recognition",
            lambda: FasterWhisperSTT(enabled=config["voice_enabled"], model_size=config["stt_model"]),
            lambda: FasterWhisperSTT(enabled=False, model_size="small"),
        )
        wakeword = (
            _build_optional_component(
                "wake-word detection",
                lambda: WakeWordDetector(config["wakeword_model_path"], enabled=config["wakeword_enabled"]),
                lambda: None,
                expected_errors=(ImportError, OSError, ValueError, WakeWordError),
            )
            if config["wakeword_model_path"] else None
        )
        recon = _build_optional_component(
            "network reconnaissance",
            lambda: NmapRecon(
                enabled=config["security_lab_enabled"],
                allowlisted_targets=config["recon_allowlisted_targets"],
                approver=lambda reason: _confirm("security:recon", reason, "high"),
            ),
            lambda: NmapRecon(enabled=False, allowlisted_targets=()),
            expected_errors=(ImportError, OSError, ValueError, ReconError),
        )
        sandbox = _build_optional_component(
            "Docker sandbox",
            lambda: DockerSandbox(
                workspace, allowed_images=config["sandbox_allowed_images"],
                enabled=config["sandbox_enabled"],
                approver=lambda reason: _confirm("sandbox:run", reason, "high"),
            ),
            lambda: DockerSandbox(workspace, enabled=False),
            expected_errors=(ImportError, OSError, ValueError, SandboxError),
        )
        firewall = _build_optional_component(
            "firewall integration",
            lambda: FirewallManager(
                enabled=config["firewall_enabled"], dry_run=config["firewall_dry_run"],
                approver=lambda reason: _confirm("defense:firewall", reason, "high"),
            ),
            lambda: FirewallManager(enabled=False, dry_run=True),
            expected_errors=(ImportError, OSError, ValueError, FirewallError),
        )
        detector = PortScanDetector()
        sniffer = PacketSniffer(detector, enabled=config["security_lab_enabled"])
        exploit_runner = ExploitRunner()
        speaker_verifier = SpeakerVerifier(enabled=False)
        # One shared composition snapshot feeds both /brain and /readiness so
        # optional capabilities cannot be reported differently by separate paths.
        brain_components = {
            "provider": ai.provider,
            "skill_agent": agent,
            "task_agent": task_agent,
            "conversation_runtime": conversation_runtime,
            "task_runtime": task_runtime,
            "specialist_runtime": local_workers,
            "memory": getattr(conversation_runtime, "memory_provider", None),
            "searchable_memory": searchable_memory,
            "planner": executive_planner,
            "knowledge_indexer": indexer,
            "recovery_engine": recovery,
            "stt": stt,
            "tts": tts,
            "wakeword": wakeword,
        }

        # Validate the real object graph before accepting user input. Optional
        # specialist/voice/memory integrations may remain disabled, but every
        # dependency required for persistent Brain chat and durable task planning
        # must be connected to the exact composed instances.
        try:
            brain_dependency_audit = build_brain_dependency_audit(
                ai.provider, conversation_runtime, task_runtime,
                executive_planner=executive_planner, planner=planner,
                knowledge_indexer=indexer, searchable_memory=searchable_memory,
                recovery_engine=recovery, recovery_audit=recovery_audit,
                specialist_runtime=local_workers,
                require_semantic_verifier=require_semantic_verifier,
            )
            _assert_brain_core_dependencies_connected(
                brain_dependency_audit,
                require_semantic_verifier=require_semantic_verifier,
            )
        except Exception:
            worker_stopped = local_workers is None
            if local_workers is not None:
                try:
                    worker_stopped = bool(local_workers.controller.stop(timeout_seconds=5.0))
                except Exception:
                    worker_stopped = False
            if worker_stopped:
                _close_runtime_resources(task_runtime, conversation_runtime)
                _close_provider_safely(ai.provider)
            else:
                print("Yuki > Provider cleanup deferred until dependent worker shutdown is confirmed.")
            raise

    except Exception:
        _shutdown_cli_resources(
            local_workers, task_runtime, conversation_runtime, ai.provider,
            semantic_verifier=semantic_verifier, verifier_provider=verifier_provider,
            timeout_seconds=5.0,
        )
        raise

    def dashboard_command(command):
        if command == "/status":
            return (f"Workspace: {workspace}\nSkills: {', '.join(agent.registry.names())}\n"
                    f"Voice enabled: {config['voice_enabled']}\nSecurity lab enabled: {config['security_lab_enabled']}\n"
                    f"Firewall enabled: {config['firewall_enabled']} (dry-run={config['firewall_dry_run']})")
        if command == "/skills":
            return "\n".join(f"{s['name']} [{s['risk']}] — {s['description']}" for s in agent.available_skills())
        return "Safe commands: /help, /status, /skills. Sensitive actions remain in the approval-gated terminal."
    
    print(DEFAULT_PERSONA.greeting)
    print("Yuki is ready. Type a message to chat, or /help for optional commands.")
    while True:
        try:
            command = input("\nYou > ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nYuki > Goodbye.")
            _shutdown_cli_resources(
                local_workers, task_runtime, conversation_runtime, ai.provider,
                semantic_verifier=semantic_verifier, verifier_provider=verifier_provider,
                timeout_seconds=10.0,
            )
            return
        if not command:
            continue
        if command in {"/quit", "/exit"}:
            print("Yuki > Goodbye.")
            _shutdown_cli_resources(
                local_workers, task_runtime, conversation_runtime, ai.provider,
                semantic_verifier=semantic_verifier, verifier_provider=verifier_provider,
                timeout_seconds=10.0,
            )
            return
        if command == "/help":
            print_help()
        elif command == "/agents" or command.startswith("/agents "):
            try:
                agent_args = shlex.split(command)
            except ValueError:
                print("Yuki > Invalid quoting. Use /agents [QUERY], /agents health, or /agents provider-health.")
                continue
            if len(agent_args) == 3 and agent_args[1] == "worker" and agent_args[2] in {"start", "stop", "status"}:
                if local_workers is None:
                    print("Yuki > Specialist worker runtime is unavailable.")
                elif agent_args[2] == "start":
                    if not _confirm("worker:start", "Start the local specialist supervisor? It processes only already-approved queued work.", "medium"):
                        print("Yuki > Worker start cancelled.")
                    else:
                        try:
                            started = local_workers.controller.start()
                            print("Yuki > Specialist worker {}.".format("started" if started else "already running"))
                        except RuntimeError as exc:
                            print("Yuki > Worker could not start ({}).".format(type(exc).__name__))
                elif agent_args[2] == "stop":
                    if not _confirm("worker:stop", "Request cooperative shutdown of the local specialist supervisor. An in-flight provider call may finish before shutdown.", "medium"):
                        print("Yuki > Worker stop cancelled.")
                    else:
                        stopped = local_workers.controller.stop(timeout_seconds=10.0)
                        print("Yuki > {}".format("Worker stopped." if stopped else "Stop requested; worker is still finishing an in-flight operation."))
                else:
                    print("Yuki > Worker service: {}".format(local_workers.controller.status()))
                continue
            if len(agent_args) == 2 and agent_args[1] in {"provider-health", "provider-probe"}:
                if local_workers is None:
                    print("Yuki > Provider health is unavailable because the worker runtime did not initialize.")
                elif agent_args[1] == "provider-probe":
                    if not _confirm("provider:probe", "Probe configured specialist providers now? This may contact configured provider endpoints.", "medium"):
                        print("Yuki > Provider probe cancelled.")
                    else:
                        try:
                            available = local_workers.probe_provider_health()
                            print("Yuki > Configured specialist provider probes: {}.".format("available" if available else "unavailable"))
                        except RuntimeError as exc:
                            print("Yuki > Provider probe unavailable ({}).".format(type(exc).__name__))
                        except Exception as exc:
                            print("Yuki > Provider probe failed ({}).".format(type(exc).__name__))
                else:
                    try:
                        provider_rows = local_workers.provider_health.snapshot()
                        if not provider_rows:
                            print("Yuki > No explicit provider probe has been recorded; execution remains health-gated.")
                        for row in provider_rows:
                            print("- {}: available={} circuit={} probe_fresh={} outcomes={} success_rate={} median_latency_ms={}".format(
                                row["provider_id"], row["available"], row["circuit_state"],
                                row["probe_fresh"], row["outcome_count"],
                                row["success_rate"], row["median_latency_ms"],
                            ))
                    except Exception as exc:
                        print("Yuki > Provider health unavailable ({}).".format(type(exc).__name__))
                continue
            if len(agent_args) == 2 and agent_args[1] == "health":
                if local_workers is None:
                    print("Yuki > Specialist health is unavailable because the worker runtime did not initialize.")
                else:
                    try:
                        health_rows = local_workers.health.snapshot()
                        if not health_rows:
                            print("Yuki > No worker heartbeat has been recorded. Workers are not reported healthy until a supervised run_forever lifecycle starts.")
                        for row in health_rows:
                            print("- {}: {} (active_workers={}, last_seen={}, error={})".format(
                                row["agent_id"], row["status"], row["active_workers"],
                                row["last_seen_at"], row["last_error_code"] or "none",
                            ))
                    except Exception as exc:
                        print("Yuki > Specialist health unavailable ({}).".format(type(exc).__name__))
                continue
            if len(agent_args) >= 3 and agent_args[1] == "manifest":
                if local_workers is None or local_workers.manifest_store is None:
                    print("Yuki > Specialist manifest governance is unavailable.")
                    continue
                store = local_workers.manifest_store
                operation = agent_args[2]
                try:
                    if operation == "submit" and len(agent_args) == 6:
                        _, _, _, agent_id, version, capability_id = agent_args
                        capability = next(
                            (item for item in CAPABILITIES if item.capability_id == capability_id),
                            None,
                        )
                        if capability is None:
                            print("Yuki > Unknown catalog capability ID.")
                            continue
                        if not _confirm(
                            "specialist:manifest-submit",
                            "Submit the exact specialist manifest for independent review?",
                            "medium",
                        ):
                            print("Yuki > Manifest submission cancelled.")
                            continue
                        submitted = store.submit(
                            owner_id=local_workers.operator_actor_id,
                            manifest={
                                "agent_id": agent_id, "name": capability.name,
                                "version": version, "capabilities": [capability_id],
                                "action": "emit", "permissions": [],
                            },
                        )
                        print("Yuki > Manifest submitted for independent review.")
                        print("Yuki > Digest: {}".format(submitted["digest"]))
                    elif operation == "list" and len(agent_args) in {3, 4}:
                        state = agent_args[3] if len(agent_args) == 4 else None
                        rows = store.list(state=state, limit=100)
                        if not rows:
                            print("Yuki > No specialist manifests matched.")
                        for row in rows:
                            manifest = row["manifest"]
                            print("- {}@{} state={} owner={} digest={}".format(
                                manifest["agent_id"], manifest["version"], row["state"],
                                row["owner_id"], row["digest"],
                            ))
                    elif operation == "review" and len(agent_args) == 7:
                        _, _, _, agent_id, version, digest, decision = agent_args
                        if decision not in {"approve", "reject"}:
                            print("Yuki > Review decision must be approve or reject.")
                            continue
                        reviewer_id, reviewer_token = _authenticate_specialist_reviewer()
                        if not _confirm(
                            "specialist:manifest-review",
                            "Record {} for manifest {}@{} ({})?".format(
                                decision, agent_id, version, digest,
                            ),
                            "high",
                        ):
                            print("Yuki > Manifest review cancelled.")
                            continue
                        reviewed = store.review(
                            reviewer_id=reviewer_id, reviewer_token=reviewer_token,
                            agent_id=agent_id,
                            version=version, expected_digest=digest,
                            approve=(decision == "approve"),
                        )
                        print("Yuki > Manifest {}.".format(reviewed["state"]))
                    elif operation == "audit" and len(agent_args) == 5:
                        rows = store.audit(
                            agent_id=agent_args[3], version=agent_args[4], limit=100,
                        )
                        for row in rows:
                            print("- {} {} {}@{} digest={} at={}".format(
                                row["actor_id"], row["action"], row["agent_id"],
                                row["version"], row["digest"], row["occurred_at"],
                            ))
                        if not rows:
                            print("Yuki > No manifest audit events found.")
                    else:
                        print("Usage: /agents manifest submit ID VERSION CAPABILITY | /agents manifest list [STATE] | /agents manifest review ID VERSION DIGEST approve|reject | /agents manifest audit ID VERSION")
                except (ValueError, KeyError, PermissionError) as exc:
                    print("Yuki > Manifest operation rejected ({}).".format(type(exc).__name__))
                except Exception as exc:
                    print("Yuki > Manifest operation failed safely ({}).".format(type(exc).__name__))
                continue
            if len(agent_args) == 5 and agent_args[1] == "activate":
                if local_workers is None:
                    print("Yuki > Specialist worker runtime is unavailable.")
                elif not _confirm(
                    "specialist:activate",
                    "Activate this exact independently reviewed manifest against a trusted host handler?",
                    "high",
                ):
                    print("Yuki > Specialist activation cancelled.")
                else:
                    try:
                        activated = local_workers.activate_specialist(
                            actor_id=local_workers.operator_actor_id,
                            agent_id=agent_args[2], version=agent_args[3],
                            expected_digest=agent_args[4],
                        )
                        print("Yuki > Specialist {}@{} activated.".format(
                            activated["agent_id"], activated["version"],
                        ))
                    except Exception as exc:
                        print("Yuki > Specialist activation rejected ({}).".format(type(exc).__name__))
                continue
            if len(agent_args) == 5 and agent_args[1] == "revoke":
                if local_workers is None:
                    print("Yuki > Specialist worker runtime is unavailable.")
                else:
                    try:
                        reviewer_id, reviewer_token = _authenticate_specialist_reviewer()
                        if not _confirm(
                            "specialist:manifest-revoke",
                            "Revoke approved manifest {}@{} ({}) and disable its active routing pin?".format(
                                agent_args[2], agent_args[3], agent_args[4],
                            ),
                            "critical",
                        ):
                            print("Yuki > Manifest revocation cancelled.")
                            continue
                        result = local_workers.revoke_specialist(
                            actor_id=local_workers.operator_actor_id,
                            reviewer_id=reviewer_id, reviewer_token=reviewer_token,
                            agent_id=agent_args[2], version=agent_args[3],
                            expected_digest=agent_args[4],
                        )
                        print("Yuki > Manifest {}. Active routing deactivated: {}.".format(
                            result["state"], result["routing_deactivated"],
                        ))
                    except Exception as exc:
                        print("Yuki > Specialist revocation rejected ({}).".format(type(exc).__name__))
                continue
            if len(agent_args) == 3 and agent_args[1] == "deactivate":
                if local_workers is None:
                    print("Yuki > Specialist worker runtime is unavailable.")
                elif not _confirm(
                    "specialist:deactivate",
                    "Disable routing and deactivate this dynamic specialist?",
                    "high",
                ):
                    print("Yuki > Specialist deactivation cancelled.")
                else:
                    try:
                        result = local_workers.deactivate_specialist(
                            actor_id=local_workers.operator_actor_id,
                            agent_id=agent_args[2],
                        )
                        print("Yuki > Specialist {} is {}.".format(
                            result["agent_id"], result["state"],
                        ))
                    except Exception as exc:
                        print("Yuki > Specialist deactivation rejected ({}).".format(type(exc).__name__))
                continue
            if len(agent_args) == 4 and agent_args[1] == "register":
                if local_workers is None:
                    print("Yuki > Specialist registry is unavailable.")
                else:
                    capability = next((item for item in CAPABILITIES if item.capability_id == agent_args[3]), None)
                    if capability is None:
                        print("Yuki > Unknown catalog capability ID.")
                    else:
                        try:
                            local_workers.coordinator.register_agent(
                                actor_id=local_workers.operator_actor_id,
                                agent=SpecialistAgent(
                                    agent_id=agent_args[2],
                                    name=capability.name,
                                    capabilities=frozenset({capability.capability_id}),
                                    action="emit",
                                ),
                            )
                            print("Yuki > Registered {} with capability {}.".format(agent_args[2], capability.capability_id))
                            print("No handler or permissions were granted; registration alone cannot execute work.")
                        except (ValueError, PermissionError) as exc:
                            print("Yuki > Registration rejected: {}".format(type(exc).__name__))
                continue
            if len(agent_args) == 3 and agent_args[1] in {"enable", "disable"}:
                if local_workers is None:
                    print("Yuki > Specialist registry is unavailable.")
                elif agent_args[2] in local_workers.activation_registry.handler_bindings:
                    print("Yuki > Dynamic specialists must use /agents activate or /agents deactivate so the reviewed activation pin and coordinator routing stay synchronized.")
                elif agent_args[1] == "enable" and agent_args[2] not in local_workers.supervisor.worker.handlers:
                    print("Yuki > Cannot enable this specialist: no trusted worker handler is registered.")
                else:
                    try:
                        updated = local_workers.coordinator.set_agent_enabled(
                            actor_id=local_workers.operator_actor_id,
                            agent_id=agent_args[2],
                            enabled=agent_args[1] == "enable",
                        )
                        state = "enabled" if updated.enabled else "disabled"
                        print("Yuki > Specialist {} is {} in the registry.".format(updated.agent_id, state))
                        print("This changes future routing only; it does not activate code or grant permissions.")
                    except (KeyError, ValueError, PermissionError) as exc:
                        print("Yuki > Specialist lifecycle change rejected: {}".format(type(exc).__name__))
                continue
            if len(agent_args) > 2:
                print("Usage: /agents [QUERY] | /agents health | /agents provider-health|provider-probe | /agents worker start|stop|status | /agents register ID CAPABILITY | /agents enable ID | /agents disable ID")
                continue
            query = agent_args[1] if len(agent_args) == 2 else ""
            registrations = ()
            handler_ids = ()
            if local_workers is not None:
                try:
                    registrations = local_workers.coordinator.list_agents(actor_id=local_workers.operator_actor_id)
                    handler_ids = tuple(
                        set(local_workers.supervisor.worker.handlers)
                        | set(local_workers.activation_registry.handler_bindings)
                    )
                except Exception as exc:
                    print("Yuki > Specialist registry unavailable ({}); showing catalog-only status.".format(type(exc).__name__))
            report = build_agent_catalog_status(registrations, handler_ids)
            print("Yuki specialist catalog: {} roles across {} domains.".format(report['total'], len(report['domains'])))
            print("Status counts: " + ", ".join("{}={}".format(key, value) for key, value in report['statuses'].items()))
            print(report['semantics'])
            matches = search_capabilities(query, limit=20) if query else ()
            if query and not matches:
                print("No catalog roles matched that search.")
            elif matches:
                status_by_id = {entry['capability_id']: entry for entry in report['entries']}
                for item in matches:
                    entry = status_by_id[item.capability_id]
                    print("- {} [{}] — {}".format(item.name, item.domain, entry['status']))
                    for agent in entry['registrations']:
                        print("  registered: {} (enabled={}, handler={})".format(agent['agent_id'], agent['enabled'], agent['handler_registered']))
            else:
                for domain, count in report['domains'].items():
                    print("- {}: {} catalog roles".format(domain, count))
        elif command == "/integrations":
            report = build_integration_report(
                {
                    "provider": ai.provider,
                    "conversation_runtime": conversation_runtime,
                    "task_runtime": task_runtime,
                    "specialist_runtime": local_workers,
                    "memory": getattr(conversation_runtime, "memory_provider", None),
                    "searchable_memory": searchable_memory,
                    "planner": executive_planner,
                    "knowledge_indexer": indexer,
                    "recovery_engine": recovery,
                    "stt": stt,
                    "tts": tts,
                    "wakeword": wakeword,
                    "recon": recon,
                    "sandbox": sandbox,
                    "firewall": firewall,
                    "sniffer": sniffer,
                    "exploit_runner": exploit_runner,
                    "skill_agent": agent,
                    "task_agent": task_agent,
                },
                config,
                registered_skill_count=len(agent.registry.names()),
            )
            print(f"Yuki integration inventory: {report['status']}")
            print(report["semantics"])
            for item in report["integrations"]:
                print(sanitize_terminal_text(f"- {item['name']}: {item['status']} — {item['detail']}"))
        elif command == "/readiness":
            try:
                report = build_readiness_report(knowledge_status=indexer.health_status(workspace=workspace)).to_dict()
                print(f"Yuki runtime: Python {report['python']} ({report['implementation']}); {report['operating_system']} / {report['architecture']}")
                for name, capability in report["capabilities"].items():
                    print(f"- {name}: {capability['status']} — {capability['detail']}")
                brain = build_brain_status(
                    brain_components,
                    voice_enabled=config["voice_enabled"],
                    wakeword_configured=bool(config["wakeword_model_path"]),
                    network_features_enabled=bool(
                        config["security_lab_enabled"] or config["sandbox_enabled"] or config["firewall_enabled"]
                    ),
                )
                print(f"Yuki Brain: {brain['status']} (runtime probes: {brain['runtime_probe']})")
                for component in brain["components"]:
                    print(f"- Brain / {component['name']}: {component['status']} — {component['detail']}")
                print(f"- Brain / tool execution: {brain['tool_execution']} — {brain['tool_execution_detail']}")
            except Exception as exc:
                # Diagnostics must never prevent the guarded core from continuing.
                print(f"Yuki > Readiness diagnostics unavailable ({type(exc).__name__}).")
        elif command == "/health":
            # Checks are read-only and explicitly registered here; no recovery is automatic.
            monitor = ResilienceMonitor([
                ("workspace_directory", lambda: workspace.is_dir()),
                ("agent_skill_interface", lambda: callable(getattr(agent, "run_skill", None))),
                ("readiness_report", lambda: isinstance(build_readiness_report(
                    knowledge_status=indexer.health_status(workspace=workspace)
                ).to_dict().get("capabilities"), dict)),
                ("knowledge_registry", lambda: indexer.health_status(workspace=workspace).get("status") == "healthy"),
            ])
            report = monitor.run().to_dict()
            print(f"Yuki health: {report['status']} (checked {report['checked_at']})")
            for check in report["checks"]:
                print(f"- {check['name']}: {check['status']} — {check['detail']} ({check['duration_ms']} ms)")
        elif command == "/recovery actions":
            print("Registered recovery handlers:")
            print("- readiness_refresh (low risk; read-only diagnostics)")
            print("No service restart, configuration edit, or code upgrade handler is registered.")
        elif command == "/recovery audit":
            for event in recovery_audit.recent():
                print("- {} | {} | {}".format(event["occurred_at"], event["action"], event["status"]))
        elif command.startswith("/recovery run "):
            payload = command[len("/recovery run "):]
            if "|" not in payload:
                print("Yuki > Use /recovery run NAME | REASON")
                continue
            action, reason = payload.split("|", 1)
            try:
                proposal = recovery.propose(action.strip(), reason.strip())
                result = recovery.execute_approved(proposal)
                recovery_audit.record(result.action or action.strip(), result.status)
                print(sanitize_terminal_text(f"Yuki recovery: {result.status} — {result.message}"))
            except (KeyError, ValueError) as exc:
                print("Yuki > Recovery request rejected: " + sanitize_terminal_text(str(exc)))
        elif command == "/status":
            print(f"Persona: {agent.persona.name}; wake word: {agent.persona.wake_word}")
            print(f"Workspace: {workspace}")
            print(f"Provider: {config['provider']} (configured adapter; availability depends on runtime/model credentials)")
            print(f"Voice: {config['voice_enabled']}; language behavior: {config['language_behavior']}; voice style preference: {config['voice_style']}")
            print(f"Spoken reply policy: {config['spoken_reply_policy']} (text replies use the durable Brain loop; automatic TTS playback is not yet wired)")
            print(f"Security lab enabled flags: recon={_component_is_enabled(recon)}; packet IDS={_component_is_enabled(sniffer)}; sandbox={_component_is_enabled(sandbox)}")
            print(f"Firewall enabled flag: {_component_is_enabled(firewall)} (dry-run={getattr(firewall, 'dry_run', True)}); Gmail configured={config['gmail_enabled']}")
            print("Optional tools check host dependencies and permissions when invoked; enabled does not mean ready.")
            print(f"Skills: {', '.join(agent.registry.names())}")
        elif command == "/skills":
            for skill in agent.available_skills():
                print(sanitize_terminal_text(f"- {skill['name']} [{skill['risk']}]: {skill['description']}"))
        elif command.startswith("/plan-run "):
            _run_executive_plan(task_runtime, conversation_runtime, executive_planner, command[len("/plan-run "):].strip(), searchable_memory, indexer, workspace)
        elif command.startswith("/plan "):
            goal = command[len("/plan "):].strip()
            if not goal:
                print("Yuki > Provide a goal: /plan research secure task execution")
                continue
            try:
                proposal = executive_planner.propose(goal)
                print(f"Yuki > Executive proposal: {proposal.proposal_digest}")
                print("Yuki > State: proposal_only; no task was submitted or executed.")
                for item in proposal.tasks:
                    task = item.task
                    dependencies = ", ".join(task.depends_on) or "none"
                    required = ", ".join(task.required_capabilities)
                    print(sanitize_terminal_text(f"- {task.task_id}: {task.description}"))
                    print(f"  requires: {required}; depends on: {dependencies}; approval: {task.requires_approval}")
                    if item.candidate_capabilities:
                        for candidate in item.candidate_capabilities:
                            print(f"  catalog candidate: {candidate['capability_id']} ({candidate['status']}); dispatchable: false")
                    else:
                        print("  catalog candidates: none; dispatchable: false")
                print("Yuki > Execution remains disabled until reviewed trusted handlers and capability manifests are configured.")
            except Exception as exc:
                print(f"Yuki > Executive planning failed safely ({type(exc).__name__}).")
        elif command.startswith("/task-durable "):
            _run_durable_task(task_runtime, conversation_runtime, command[len("/task-durable "):].strip())
        elif command.startswith("/task "):
            goal = command[len("/task "):].strip()
            if not goal:
                print("Yuki > Provide a task goal: /task summarize the available time and file skills")
                continue
            _run_durable_task(task_runtime, conversation_runtime, goal)
        elif command in {"/brain", "/brain status"}:
            report = build_brain_status(
                brain_components,
                voice_enabled=config["voice_enabled"],
                wakeword_configured=bool(config["wakeword_model_path"]),
                network_features_enabled=bool(
                    config["security_lab_enabled"] or config["sandbox_enabled"] or config["firewall_enabled"]
                ),
            )
            print("Yuki Brain core readiness: ready (required startup dependency gate passed)")
            print(f"Yuki Brain composition: {report['status']} (runtime probes: {report['runtime_probe']})")
            for component in report["components"]:
                print(f"- {component['name']}: {component['status']} — {component['detail']}")
            print(f"- Tool execution: {report['tool_execution']} — {report['tool_execution_detail']}")
        elif command == "/brain dependencies":
            audit = brain_dependency_audit
            print("Yuki Brain core readiness: ready (required startup dependency gate passed)")
            print(f"Yuki Brain dependency graph: {audit['status']} (side effects: {audit['side_effects']})")
            for check in audit["checks"]:
                print(f"- {check['key']}: {check['status']} — {check['detail']}")
            print(f"- Tool execution: {audit['tool_execution']}")
        elif command == "/task-runtime":
            if task_runtime is None:
                print("Yuki > Durable task runtime is unavailable.")
            else:
                print(f"Yuki durable task runtime: {task_runtime.health}")
        elif command == "/task-run-once":
            if task_runtime is None:
                print("Yuki > Durable task runtime is unavailable.")
            else:
                try:
                    if conversation_runtime is None:
                        print("Yuki > An active local Brain session is required for scoped task execution.")
                        continue
                    owner_id = conversation_runtime.owner_id
                    conversations = conversation_runtime.conversations
                    items = conversations.list(owner_id=owner_id, limit=1)
                    current = items[0] if items else conversations.create(owner_id=owner_id)
                    result = task_runtime.run_once(
                        owner_id=owner_id, session_id=current["conversation_id"],
                    )
                    if result is None:
                        print("Yuki > No approved durable task was available in this conversation.")
                    else:
                        print("Yuki > Durable task processing result (execution-recorded; not independently semantically verified):")
                        print(result)
                except Exception as exc:
                    print(f"Yuki > Durable task execution failed safely ({type(exc).__name__}).")
        elif command.startswith("/chat "):
            prompt = command[len("/chat "):].strip()
            if not prompt:
                print("Yuki > Provide a message: /chat Hello Yuki")
                continue
            _reply_to_brain(conversation_runtime, prompt)
        elif command.startswith("/ask "):
            prompt = command[len("/ask "):].strip()
            if not prompt:
                print("Yuki > Provide a prompt: /ask explain a Python decorator")
                continue
            # Keep every user-facing AI answer on the persistent Brain path.
            # Direct provider.generate()/YukiAgent.ask() bypasses evidence and
            # semantic acceptance checks, so /ask is an alias for Brain chat.
            _reply_to_brain(conversation_runtime, prompt)
        elif command.startswith("/ask-cloud "):
            print(
                "Yuki > Direct cloud answers are disabled because they bypass "
                "Brain evidence and semantic checks. Use normal chat with the "
                "configured provider; no cloud request was sent."
            )
        elif command.startswith("/skill "):
            parts = command.split(maxsplit=2)
            if len(parts) < 2 or not parts[1].strip():
                print("Yuki > Use /skill NAME [ARG].")
                continue
            name, argument = parts[1], parts[2] if len(parts) > 2 else ""
            try:
                response = agent.run_skill(name, argument)
                print(sanitize_terminal_text(f"Yuki > Skill execution result (not independently semantically verified): {response.message}"))
                if response.ok and response.data is not None:
                    print("Skill output (tool-provided data; verify before relying on factual claims):")
                    print(sanitize_terminal_text(str(response.data)))
            except Exception as exc:
                print(f"Yuki > Skill operation failed safely ({type(exc).__name__}).")
        elif command.startswith("/plan-basic "):
            goal = command[len("/plan-basic "):].strip()
            try:
                matches = searchable_memory.search(goal, limit=5)
                plan = planner.propose(goal, memory_context=[m["text"] for m in matches])
                print(f"Plan for: {plan.goal}")
                for number, step in enumerate(plan.steps, 1):
                    print(sanitize_terminal_text(f"{number}. {step.action}: {step.description} (approval required: {step.requires_approval})"))
                if plan.memory_context:
                    print("Relevant local memory:")
                    for item in plan.memory_context:
                        print(sanitize_terminal_text(f"- {item[:300]}"))
                print("Yuki > Proposal only; no actions were executed.")
            except ValueError as exc:
                print("Yuki > Cannot plan: " + sanitize_terminal_text(str(exc)))
        elif command.startswith("/memory add "):
            note = command[len("/memory add "):].strip()
            if _confirm("memory:add", "Save the supplied note to local Yuki memory."):
                try:
                    item = memory.add(note)
                    print(f"Yuki > Saved note {item['id']}.")
                except (ValueError, RuntimeError) as exc:
                    print("Yuki > Memory was not changed: " + sanitize_terminal_text(str(exc)))
            else:
                print("Yuki > Memory write cancelled.")
        elif command == "/memory list":
            for item in memory.list():
                print(sanitize_terminal_text(f"{item['id']} [{item.get('category', 'note')}] {item['created_at']}: {item['text']}"))
        elif command.startswith("/memory search "):
            try:
                for item in searchable_memory.search(command[len("/memory search "):], limit=10):
                    print(sanitize_terminal_text(f"{item['score']:.3f} {item['id']}: {item['text']}"))
            except ValueError as exc:
                print("Yuki > Search failed: " + sanitize_terminal_text(str(exc)))
        elif command.startswith("/memory delete "):
            memory_id = command[len("/memory delete "):].strip()
            if _confirm("memory:delete", f"Delete memory entry {memory_id}."):
                print("Yuki > Deleted." if memory.delete(memory_id) else "Yuki > Entry not found.")
            else:
                print("Yuki > Memory deletion cancelled.")
        elif command == "/memory clear":
            if _confirm("memory:clear", "Permanently delete all local memory entries.", "high"):
                print(f"Yuki > Deleted {memory.clear()} entries.")
            else:
                print("Yuki > Memory clear cancelled.")
        elif command == "/knowledge status":
            try:
                print(indexer.health_status(workspace=workspace))
            except (OSError, RuntimeError, ValueError) as exc:
                print(f"Yuki > Knowledge diagnostics unavailable ({type(exc).__name__}).")
        elif command.startswith("/knowledge index "):
            relative_path = command[len("/knowledge index "):].strip()
            if not _confirm("knowledge:index", f"Read and index {relative_path!r} inside the workspace."):
                print("Yuki > Indexing cancelled.")
                continue
            try:
                print(indexer.index_file(relative_path, workspace=workspace))
            except (ValueError, OSError, RuntimeError) as exc:
                print("Yuki > Indexing failed: " + sanitize_terminal_text(str(exc)))
        elif command.startswith("/knowledge remove "):
            relative_path = command[len("/knowledge remove "):].strip()
            if not _confirm("knowledge:remove", f"Remove {relative_path!r} from active knowledge retrieval; preserve its history?", "medium"):
                print("Yuki > Removal cancelled.")
                continue
            try:
                print(indexer.remove_source(relative_path, workspace=workspace))
            except (ValueError, OSError, RuntimeError) as exc:
                print("Yuki > Source removal failed: " + sanitize_terminal_text(str(exc)))
        elif command == "/knowledge reconcile":
            if not _confirm("knowledge:reconcile", "Reconcile registered sources and identify orphaned imported chunks.", "medium"):
                print("Yuki > Reconciliation cancelled.")
                continue
            try:
                print(indexer.reconcile(workspace=workspace))
            except (ValueError, OSError, RuntimeError) as exc:
                print("Yuki > Reconciliation failed: " + sanitize_terminal_text(str(exc)))
        elif command == "/knowledge recover":
            if not _confirm("knowledge:recover", "Restore the last valid registry backup and quarantine every source pending re-index.", "high"):
                print("Yuki > Registry recovery cancelled.")
                continue
            try:
                print(indexer.recover_registry(workspace=workspace))
            except (ValueError, OSError, RuntimeError) as exc:
                print("Yuki > Registry recovery failed: " + sanitize_terminal_text(str(exc)))
        elif command.startswith("/reminder add "):
            payload = command[len("/reminder add "):]
            if "|" not in payload:
                print("Yuki > Use /reminder add 2026-12-31T18:00:00+00:00 | reminder text")
                continue
            timestamp, reminder_text = payload.split("|", 1)
            try:
                due_at = datetime.fromisoformat(timestamp.strip())
                if due_at.tzinfo is None or due_at.utcoffset() is None:
                    raise ValueError("include a timezone offset such as +00:00")
                item = reminders.add(reminder_text.strip(), due_at)
                print(f"Yuki > Reminder saved ({item['id']}); no background actions will run.")
            except (ValueError, RuntimeError) as exc:
                print("Yuki > Reminder was not saved: " + sanitize_terminal_text(str(exc)))
        elif command == "/reminders":
            for item in reminders.list():
                print(sanitize_terminal_text(f"{item['id']} [{'delivered' if item.get('delivered') else 'pending'}] {item['due_at']}: {item['text']}"))
        elif command == "/reminders due":
            due = reminders.due()
            if not due: print("Yuki > No reminders are due.")
            for item in due: print(sanitize_terminal_text(f"Yuki reminder: {item['text']} (due {item['due_at']})"))
        elif command == "/evolution status":
            print(evolution.status())
        elif command.startswith("/evolution record "):
            payload = command[len("/evolution record "):]
            if "|" not in payload:
                print("Yuki > Use /evolution record feedback | concise observation")
                continue
            category, summary = payload.split("|", 1)
            try:
                item = evolution.record(category.strip(), summary.strip())
                print(f"Yuki > Recorded local evolution observation {item['id']}; secret-like strings are redacted.")
            except (ValueError, RuntimeError) as exc:
                print("Yuki > Observation was not recorded: " + sanitize_terminal_text(str(exc)))
        elif command == "/evolution run":
            if not _confirm("evolution:run", "Analyze explicitly recorded local observations and create review proposals. No actions or code changes will run."):
                print("Yuki > Evolution cycle cancelled.")
                continue
            try:
                report = evolution.run_cycle()
                print(f"Yuki > Reviewed {report['observations_reviewed']} observations; {len(report['proposals'])} proposals await review.")
                for proposal in report["proposals"]:
                    print(sanitize_terminal_text(f"- {proposal['id']} [{proposal['kind']}] {proposal['title']}: {proposal['detail']}"))
                print(f"Report saved locally: {evolution.report_path}")
            except (ValueError, RuntimeError) as exc:
                print("Yuki > Evolution cycle failed safely: " + sanitize_terminal_text(str(exc)))
        elif command.startswith("/evolution review "):
            parts = command.split(maxsplit=3)
            if len(parts) != 4 or parts[3].split()[-1] not in {"accept", "reject"}:
                print("Yuki > Use /evolution review PROPOSAL_ID accept|reject")
                continue
            proposal_id, decision = parts[2], parts[3].strip()
            decision = "accepted_for_manual_followup" if decision == "accept" else "rejected"
            if not _confirm("evolution:review", f"Record review decision {decision!r} for proposal {proposal_id}."):
                print("Yuki > Proposal review cancelled.")
                continue
            try:
                print("Yuki > " + str(evolution.review(proposal_id, decision)))
            except (ValueError, RuntimeError) as exc:
                print("Yuki > Proposal was not changed: " + sanitize_terminal_text(str(exc)))
        elif command == "/voice status":
            print(f"Voice opt-in: {config['voice_enabled']}; recording starts only on explicit request.")
            print(f"Language behavior: {config['language_behavior']}; STT uses automatic detection by default.")
            print(f"Voice style preference: {config['voice_style']} (actual voice depends on installed TTS model).")
            print(f"Spoken reply policy: {config['spoken_reply_policy']} (text replies use the durable Brain loop; automatic TTS playback of conversation replies is not yet wired).")
            print(f"TTS backend: {tts.backend}; enabled: {tts.enabled}; Piper model configured: {bool(config['piper_model_path'])}")
            print(f"Wake word configured: {wakeword is not None}; continuous listening is not implemented.")
        elif command.startswith("/voice record "):
            try:
                seconds = int(command[len("/voice record "):].strip())
                if not _confirm("voice:record", f"Record up to {seconds} seconds from the microphone.", "medium"):
                    print("Yuki > Recording cancelled.")
                    continue
                output = workspace / "audio" / f"recording-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')}.wav"
                recorded = stt.record_wav(output, seconds=seconds)
                result = stt.transcribe_file(recorded)
                print(sanitize_terminal_text(f"Yuki transcript ({result['language']}): {result['text']}"))
            except (ValueError, STTError) as exc:
                print("Yuki > Recording/transcription unavailable: " + sanitize_terminal_text(str(exc)))
        elif command.startswith("/voice speak "):
            try:
                if not _confirm("voice:speak", "Speak the supplied text using local TTS.", "low"):
                    print("Yuki > Speech cancelled.")
                    continue
                tts.speak(command[len("/voice speak "):])
                print("Yuki > Finished speaking.")
            except (TTSError, ValueError) as exc:
                print("Yuki > Speech unavailable: " + sanitize_terminal_text(str(exc)))
        elif command.startswith("/voice transcribe "):
            try:
                if not _confirm("voice:transcribe", "Transcribe the selected local audio file.", "medium"):
                    print("Yuki > Transcription cancelled.")
                    continue
                result = stt.transcribe_file(command[len("/voice transcribe "):].strip())
                print(sanitize_terminal_text(f"Yuki transcript ({result['language']}): {result['text']}"))
            except (STTError, ValueError) as exc:
                print("Yuki > Transcription unavailable: " + sanitize_terminal_text(str(exc)))
        elif command == "/voice wakeword status":
            if not wakeword:
                print("Yuki > No model path configured. Set wakeword_model_path and enable YUKI_WAKEWORD_ENABLED.")
            else:
                try:
                    wakeword.load()
                    print("Yuki > Detector model loaded. No continuous microphone listener is active.")
                except WakeWordError as exc:
                    print("Yuki > Wake-word detector unavailable: " + sanitize_terminal_text(str(exc)))
        elif command.startswith("/voice wakeword listen "):
            if not wakeword:
                print("Yuki > No wake-word model path is configured.")
                continue
            try:
                seconds = int(command[len("/voice wakeword listen "):].strip())
                if not _confirm("voice:wakeword", f"Listen to the microphone for up to {seconds} seconds for the configured wake phrase.", "medium"):
                    print("Yuki > Listening cancelled.")
                    continue
                wakeword.load()
                result = wakeword.listen_once(seconds=seconds)
                if not result["detected"]:
                    print("Yuki > Wake phrase was not detected in this listening window.")
                else:
                    print(f"Yuki > Wake phrase detected: {result['scores']}. Starting a separate 5-second recording for transcription.")
                    output = workspace / "audio" / f"wake-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')}.wav"
                    recorded = stt.record_wav(output, seconds=5)
                    transcript = stt.transcribe_file(recorded)
                    print(sanitize_terminal_text(f"Yuki transcript ({transcript['language']}): {transcript['text']}"))
            except (ValueError, WakeWordError, STTError) as exc:
                print("Yuki > Wake-word flow unavailable: " + sanitize_terminal_text(str(exc)))
        elif command.startswith("/voice speaker-check "):
            try:
                print(speaker_verifier.verify(command[len("/voice speaker-check "):].strip()))
            except SpeakerVerificationError as exc:
                print("Yuki > " + sanitize_terminal_text(str(exc)))
        elif command == "/security status":
            print(f"Recon enabled flag: {_component_is_enabled(recon)}; allowed private lab IPs: {len(config['recon_allowlisted_targets'])}; host Nmap availability is checked when invoked.")
        elif command.startswith("/security recon "):
            try:
                result = recon.scan_common_tcp(command[len("/security recon "):].strip())
                print(f"Yuki > Scan finished for {result['target']} (exit {result['returncode']}).")
                print(sanitize_terminal_text(result["output"]))
                if result["errors"]: print(sanitize_terminal_text(result["errors"]))
            except (ReconError, ValueError) as exc:
                print("Yuki > Recon blocked/unavailable: " + sanitize_terminal_text(str(exc)))
        elif command == "/sandbox status":
            print(f"Sandbox enabled flag: {_component_is_enabled(sandbox)}; allow-listed images: {len(config['sandbox_allowed_images'])}; Docker availability is checked when invoked.")
        elif command.startswith("/sandbox run "):
            payload = command[len("/sandbox run "):]
            if "|" not in payload:
                print("Yuki > Use /sandbox run IMAGE@sha256:DIGEST | program arg1 arg2")
                continue
            image, argv_text = payload.split("|", 1)
            try:
                result = sandbox.run(image.strip(), shlex.split(argv_text))
                print(sanitize_terminal_text(f"Yuki > Sandbox exit {result['returncode']}\n{result['stdout']}\n{result['stderr']}"))
            except (SandboxError, ValueError) as exc:
                print("Yuki > Sandbox blocked/unavailable: " + sanitize_terminal_text(str(exc)))
        elif command == "/defense status":
            print(f"Packet IDS enabled flag: {_component_is_enabled(sniffer)}; firewall enabled flag: {_component_is_enabled(firewall)}; dry-run: {getattr(firewall, 'dry_run', True)}")
            print("Packet capture and firewall host support are checked when those operations are invoked.")
            print("Packet IDS only raises alerts; it does not automatically block sources.")
        elif command == "/defense sniff":
            def alert_callback(alert):
                print(f"Yuki alert: suspected port scan from {alert['source_ip']} across {alert['unique_ports']} ports.")
                if _confirm("defense:block", f"Block suspected source {alert['source_ip']}?", "high"):
                    try:
                        print(firewall.block_temporary(alert["source_ip"], seconds=300))
                    except FirewallError as exc:
                        print("Yuki > Block not applied: " + sanitize_terminal_text(str(exc)))
            if not _confirm("defense:sniff", "Capture up to 500 packets for at most 30 seconds on the default interface.", "high"):
                print("Yuki > Capture cancelled.")
                continue
            try:
                sniffer.sniff(packet_limit=500, timeout=30, on_alert=alert_callback)
            except IDSError as exc:
                print("Yuki > IDS unavailable: " + sanitize_terminal_text(str(exc)))
        elif command.startswith("/defense block "):
            ip = command[len("/defense block "):].strip()
            try:
                print(firewall.block_temporary(ip, seconds=300))
            except FirewallError as exc:
                print("Yuki > Firewall action blocked/unavailable: " + sanitize_terminal_text(str(exc)))
        elif command.startswith("/defense remove "):
            rule_id = command[len("/defense remove "):].strip()
            try:
                print(firewall.remove(rule_id))
            except FirewallError as exc:
                print("Yuki > Firewall removal blocked/unavailable: " + sanitize_terminal_text(str(exc)))
        elif command == "/metasploit status":
            print(exploit_runner.status()["message"])
        elif command == "/dashboard":
            if local_workers is None:
                print("Yuki > Dashboard unavailable because the specialist worker runtime did not initialize.")
                continue
            try:
                from ui.dashboard import run_dashboard
                def authorize_dashboard(actor_id, action):
                    return (
                        actor_id == local_workers.operator_actor_id
                        and action in {"worker:run", "task:approve", "task:cancel"}
                    )

                run_dashboard(
                    agent,
                    command_handler=dashboard_command,
                    task_runtime=local_workers.runtime,
                    actor_id=local_workers.operator_actor_id,
                    worker_supervisor=local_workers.supervisor,
                    authorize=authorize_dashboard,
                    coordinator=local_workers.coordinator,
                    approval_session_id=local_workers.approval_session_id,
                )
            except RuntimeError as exc:
                print("Yuki > Dashboard unavailable: " + sanitize_terminal_text(str(exc)))
        elif command.startswith("/"):
            print("Yuki > Unknown command. Use /help to see available shortcuts.")
        else:
            # Ordinary text is the default interaction: no /chat prefix needed.
            _reply_to_brain(conversation_runtime, command)


if __name__ == "__main__":
    main()