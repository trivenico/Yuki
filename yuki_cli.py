"""Thin CLI entry point for Yuki's provider, diagnostics and persistent chat."""
from __future__ import annotations

import argparse
import json
from dataclasses import asdict
import uuid
from getpass import getpass
from pathlib import Path
from collections.abc import Callable, Sequence

# Keep parser/import and packaging operations independent from optional runtime
# stacks. These compatibility wrappers preserve the injectable CLI seams while
# loading each implementation only when a command actually needs it.
def load_config(*args, **kwargs):
    from core.config import load_config as implementation
    return implementation(*args, **kwargs)


def build_local_conversation_runtime(*args, **kwargs):
    from core.local_cli_runtime import build_local_conversation_runtime as implementation
    return implementation(*args, **kwargs)


def config_path(*args, **kwargs):
    from core.portable_paths import config_path as implementation
    return implementation(*args, **kwargs)


def desktop_data_root(*args, **kwargs):
    from core.portable_paths import desktop_data_root as implementation
    return implementation(*args, **kwargs)


def BuiltInAuthService(*args, **kwargs):
    from core.auth import BuiltInAuthService as implementation
    return implementation(*args, **kwargs)


def prepare_private_desktop_root(*args, **kwargs):
    from ui.desktop.storage import prepare_private_desktop_root as implementation
    return implementation(*args, **kwargs)


def build_readiness_report(*args, **kwargs):
    from core.readiness import build_readiness_report as implementation
    return implementation(*args, **kwargs)


def create_provider(*args, **kwargs):
    from providers.factory import create_provider as implementation
    return implementation(*args, **kwargs)


def build_provider_application_runtime(*args, **kwargs):
    from core.provider_application_runtime import build_provider_application_runtime as implementation
    return implementation(*args, **kwargs)


def run_provider_setup(*args, **kwargs):
    from core.provider_setup import run_provider_setup as implementation
    return implementation(*args, **kwargs)


def save_provider_preferences(*args, **kwargs):
    from core.provider_setup import save_provider_preferences as implementation
    return implementation(*args, **kwargs)


def build_provider_readiness(*args, **kwargs):
    from core.provider_readiness import build_provider_readiness as implementation
    return implementation(*args, **kwargs)


def build_local_brain_application_runtime(*args, **kwargs):
    from core.local_brain_application_runtime import build_local_brain_application_runtime as implementation
    return implementation(*args, **kwargs)


def build_yuki_application_runtime(*args, **kwargs):
    from core.yuki_application_runtime import build_yuki_application_runtime as implementation
    return implementation(*args, **kwargs)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="yuki", description="Yuki AI assistant")
    sub = parser.add_subparsers(dest="command", required=True)

    doctor = sub.add_parser("doctor", help="Report local runtime and selected-provider setup readiness")
    doctor.add_argument(
        "--strict", action="store_true",
        help="Return non-zero when the selected provider is not configured",
    )
    sub.add_parser("setup", help="Choose OpenAI, Ollama, Gemini CLI, or explicit Hybrid routing")
    sub.add_parser("provider-status", help="Check the configured provider")
    sub.add_parser("provider-catalog", help="List provider implementations and readiness without switching providers")
    provider_select = sub.add_parser("provider-select", help="Explicitly switch the active provider")
    provider_select.add_argument("provider", help="Provider ID shown by provider-catalog")
    provider_select.add_argument("--confirm", action="store_true", help="Confirm the provider switch and its data-routing implications")
    sub.add_parser("provider-test", help="Send a minimal live request to verify provider connectivity")
    sub.add_parser("ollama-models", help="List installed local Ollama models without pulling or selecting them")
    model_verify = sub.add_parser("model-verify", help="Verify a local model manifest and artifact hashes without loading weights")
    model_verify.add_argument("manifest", help="Manifest path relative to the configured workspace/models directory")
    ollama_select = sub.add_parser("ollama-select-model", help="Select an already-installed Ollama model")
    ollama_select.add_argument("model", help="Exact installed model identifier from ollama-models")
    ollama_select.add_argument("--confirm", action="store_true", help="Confirm changing the persisted local Ollama model preference")

    ask = sub.add_parser("ask", help="Send one prompt to the configured provider")
    ask.add_argument("prompt", help="Prompt text")

    memory = sub.add_parser("memory", help="Manage owner-isolated saved memory notes")
    memory_commands = memory.add_subparsers(dest="memory_command", required=True)
    memory_add = memory_commands.add_parser("add", help="Save an explicitly supplied memory note")
    memory_add.add_argument("text", nargs="+", help="Note text to save")
    memory_add.add_argument("--category", choices=("note", "preference", "lesson"), default="note")
    memory_list = memory_commands.add_parser("list", help="List saved notes for the local owner")
    memory_list.add_argument("--limit", type=int, choices=range(1, 201), default=50)
    memory_delete = memory_commands.add_parser("delete", help="Delete one exact saved note")
    memory_delete.add_argument("memory_id")
    memory_delete.add_argument("--confirm", action="store_true", help="Confirm deletion of this exact memory ID")
    memory_context = memory_commands.add_parser("context", help="Manage consent to include saved notes in conversation context")
    context_commands = memory_context.add_subparsers(dest="memory_context_command", required=True)
    context_commands.add_parser("status", help="Show current memory-context consent")
    context_enable = context_commands.add_parser("enable", help="Allow saved notes to be considered in conversation context")
    context_enable.add_argument("--confirm", action="store_true", help="Confirm enabling memory context")
    context_disable = context_commands.add_parser("disable", help="Stop including saved notes in conversation context")
    context_disable.add_argument("--confirm", action="store_true", help="Confirm disabling memory context")

    learning = sub.add_parser("learning", help="Manage consent-gated local learning and model-training signals")
    learning_commands = learning.add_subparsers(dest="learning_command", required=True)
    learning_commands.add_parser("status", help="Show independent local-learning and model-training permissions")
    learning_commands.add_parser("summary", help="Show aggregate structured learning statistics")
    learning_commands.add_parser("insights", help="Show deterministic advisory recommendations from aggregate outcomes")
    learning_consent = learning_commands.add_parser("consent", help="Manage explicit learning permissions")
    learning_consent_commands = learning_consent.add_subparsers(dest="learning_consent_command", required=True)
    learning_consent_commands.add_parser("status", help="Show both learning permissions")
    for action in ("enable", "disable"):
        consent_action = learning_consent_commands.add_parser(action, help=f"Explicitly {action} one learning permission")
        consent_action.add_argument("scope", choices=("local-learning", "model-training"))
        consent_action.add_argument("--confirm", action="store_true", help="Confirm this consent change")
    learning_delete = learning_commands.add_parser("delete", help="Delete all structured learning signals for this owner")
    learning_delete.add_argument("--confirm", action="store_true", help="Confirm deletion of this owner's learning history")

    sub.add_parser("chat", help="Start persistent local conversation chat")
    sub.add_parser("web", help="Start the authenticated local browser interface")
    sub.add_parser("desktop", help="Start the native Yuki desktop application")

    brain = sub.add_parser("brain", help="Plan and inspect durable Yuki Brain tasks")
    brain_commands = brain.add_subparsers(dest="brain_command", required=True)
    brain_plan = brain_commands.add_parser("plan", help="Create a durable specialist plan")
    brain_plan.add_argument("goal", help="Goal for Yuki Brain to decompose")
    brain_plan.add_argument("--request-id", help="Stable retry key for this request")
    brain_status = brain_commands.add_parser("status", help="Inspect a durable Brain plan")
    brain_status.add_argument("plan_id", help="Persisted plan identifier")

    brain_tasks = brain_commands.add_parser("tasks", help="Inspect durable specialist tasks")
    task_commands = brain_tasks.add_subparsers(dest="task_command", required=True)
    task_list = task_commands.add_parser("list", help="List redacted task summaries")
    task_list.add_argument("--state", help="Filter by durable task state")
    task_list.add_argument("--limit", type=int, choices=range(1, 101), default=20)
    task_approve = task_commands.add_parser("approve", help="Approve one exact queued task version")
    task_approve.add_argument("task_id")
    task_approve.add_argument("--version", type=int, required=True)
    task_commands.add_parser("run-cycle", help="Run one explicitly confirmed bounded worker cycle")

    capabilities = sub.add_parser("capabilities", help="Inspect registered capability contracts")
    capability_commands = capabilities.add_subparsers(dest="capability_command", required=True)
    capability_commands.add_parser("list", help="List capability manifest entries and evidence status")

    skills = sub.add_parser("skills", help="Inspect local skill candidates safely")
    skill_commands = skills.add_subparsers(dest="skill_command", required=True)
    skill_commands.add_parser("scan", help="Statically scan skills without importing or executing them")
    skill_route = skill_commands.add_parser("route", help="Recommend relevant skills without executing them")
    skill_route.add_argument("task", nargs="+", help="Task description to classify")
    skill_route.add_argument("--limit", type=int, choices=range(1, 11), default=3)
    skill_commands.add_parser("manifests", help="Discover JSON skill manifests without importing or executing them")
    skill_approvals = skill_commands.add_parser("approvals", help="Inspect persistent manifest approvals")
    approval_commands = skill_approvals.add_subparsers(dest="approval_command", required=True)
    approval_commands.add_parser("list", help="List approved and revoked manifest digests")
    approval_commands.add_parser("audit", help="Compare stored approvals with current manifests")
    skill_approve = skill_commands.add_parser("approve", help="Approve the current manifest digest after confirmation")
    skill_approve.add_argument("name", help="Exact discovered skill name")
    skill_revoke = skill_commands.add_parser("revoke", help="Revoke an exact approved manifest digest")
    skill_revoke.add_argument("name", help="Exact skill name")
    skill_revoke.add_argument("--sha256", required=True, help="Exact manifest SHA-256 digest")
    skill_commands.add_parser("audit", help="Compare skill modules with static registry wiring")
    external = skill_commands.add_parser("external", help="Manage quarantined third-party skill metadata; never executes imported code")
    external_commands = external.add_subparsers(dest="external_command", required=True)
    external_stage = external_commands.add_parser("stage", help="Import a bounded skill pack into quarantine")
    external_stage.add_argument("source_file")
    external_stage.add_argument("--id", required=True, dest="skill_id")
    external_stage.add_argument("--repository", required=True)
    external_stage.add_argument("--source-path", required=True)
    external_stage.add_argument("--commit", required=True)
    external_stage.add_argument("--license", default="UNKNOWN", dest="license_id")
    external_list = external_commands.add_parser("list", help="List metadata-only external skill records")
    external_list.add_argument("--state", choices=("quarantined", "reviewed", "enabled", "disabled", "revoked"))
    external_show = external_commands.add_parser("show", help="Show one quarantined skill record")
    external_show.add_argument("skill_id")
    external_review = external_commands.add_parser("review", help="Record security and license review")
    external_review.add_argument("skill_id")
    external_enable = external_commands.add_parser("enable", help="Enable a reviewed record (does not load or execute code)")
    external_enable.add_argument("skill_id")
    external_disable = external_commands.add_parser("disable", help="Disable an enabled or reviewed record")
    external_disable.add_argument("skill_id")
    external_revoke = external_commands.add_parser("revoke", help="Revoke an external skill record")
    external_revoke.add_argument("skill_id")

    agents = sub.add_parser("agents", help="Inspect registered Yuki specialist profiles")
    agent_commands = agents.add_subparsers(dest="agent_command", required=True)
    catalog = agent_commands.add_parser("catalog", help="Inspect the built-in specialist catalog")
    catalog_commands = catalog.add_subparsers(dest="catalog_command", required=True)
    catalog_commands.add_parser("list", help="List all bounded specialist profiles")

    auth = sub.add_parser("auth", help="Manage the local Yuki owner account")
    auth_commands = auth.add_subparsers(dest="auth_command", required=True)
    auth_commands.add_parser("bootstrap-admin", help="Create the first local administrator account")
    return parser


def _write_json(value, output_fn: Callable[[str], object] = print) -> None:
    output_fn(json.dumps(value, indent=2, ensure_ascii=False, sort_keys=True))


def _run_external_skill_command(args, *, config_loader, input_fn, output_fn) -> int:
    """Manage quarantined skill metadata; this command path never imports skill code."""
    from core.external_skill_catalog import ExternalSkillCatalog
    from core.local_owner_identity import load_or_create_local_owner_id

    try:
        config = config_loader()
        workspace_value = config.get("workspace") if isinstance(config, dict) else None
        if not isinstance(workspace_value, (str, Path)) or not str(workspace_value).strip():
            raise ValueError("A configured local workspace is required.")
        workspace = Path(workspace_value).expanduser()
        workspace.mkdir(parents=True, exist_ok=True)
        actor = load_or_create_local_owner_id(workspace)
        catalog = ExternalSkillCatalog(workspace / "external_skill_catalog")

        if args.external_command == "stage":
            record = catalog.stage(
                args.source_file, skill_id=args.skill_id,
                repository=args.repository, source_path=args.source_path,
                commit=args.commit, license_id=args.license_id,
            )
            _write_json({
                "skill_id": record["skill_id"], "name": record["name"],
                "trust_state": record["trust_state"],
                "content_sha256": record["source"]["content_sha256"],
                "execution_enabled": False,
            }, output_fn)
            return 0

        if args.external_command == "list":
            _write_json({
                "execution_enabled": False,
                "records": catalog.list(trust_state=args.state),
            }, output_fn)
            return 0

        if args.external_command == "show":
            _write_json(catalog.get(args.skill_id), output_fn)
            return 0

        if args.external_command == "review":
            security = input_fn("Have you completed a security review of this exact source? [y/N] ")
            if not isinstance(security, str) or security.strip().lower() not in {"y", "yes"}:
                output_fn("Yuki: Security review not confirmed; record remains quarantined.")
                return 2
            license_review = input_fn("Have you verified the source license and usage rights? [y/N] ")
            if not isinstance(license_review, str) or license_review.strip().lower() not in {"y", "yes"}:
                output_fn("Yuki: License review not confirmed; record remains quarantined.")
                return 2
            note = input_fn("Review note (required, max 2000 characters): ")
            confirmation = input_fn("Record this review for this quarantined skill? [y/N] ")
            if not isinstance(confirmation, str) or confirmation.strip().lower() not in {"y", "yes"}:
                output_fn("Yuki: Review cancelled; record remains quarantined.")
                return 2
            record = catalog.review(
                args.skill_id, reviewer=actor, security_reviewed=True,
                license_reviewed=True, note=note, confirm=True,
            )
        else:
            action = args.external_command
            confirmation = input_fn(
                f"Confirm {action} for external skill {args.skill_id}? [y/N] "
            )
            if not isinstance(confirmation, str) or confirmation.strip().lower() not in {"y", "yes"}:
                output_fn(f"Yuki: {action.title()} cancelled.")
                return 2
            record = getattr(catalog, action)(
                args.skill_id, actor=actor, confirm=True,
            )

        _write_json({
            "skill_id": record["skill_id"],
            "trust_state": record["trust_state"],
            "updated_at": record["updated_at"],
            "execution_enabled": False,
            "note": "Lifecycle state changes do not import, register, or execute external code.",
        }, output_fn)
        return 0
    except Exception as exc:
        output_fn(f"Yuki external skill operation failed ({type(exc).__name__}).")
        return 4


def _safe_ask(provider, prompt: str) -> tuple[str, int]:
    """Return a sanitized response and non-zero status for provider failures."""
    if not isinstance(prompt, str) or not prompt.strip():
        return "Yuki: Please enter a message.", 2
    try:
        if not provider.is_available():
            return "Yuki: The configured provider is unavailable.", 3
        answer = provider.generate(prompt.strip())
    except Exception as exc:
        return f"Yuki: Provider request failed ({type(exc).__name__}).", 4
    if not isinstance(answer, str) or not answer.strip():
        return "Yuki: Provider returned an invalid response.", 4
    return answer, 0


def _run_persistent_chat(runtime, *, input_fn, output_fn) -> int:
    """Run a durable chat session; commands never execute local tools."""
    conversations = runtime.conversations
    owner_id = runtime.owner_id
    items = conversations.list(owner_id=owner_id, limit=1)
    current = items[0] if items else conversations.create(owner_id=owner_id)
    output_fn(
        "Yuki persistent chat. /new, /list, /use ID, /history, "
        "/memory context status|enable|disable, /help, /quit. "
        "Tool execution is disabled."
    )

    while True:
        try:
            message = input_fn("You> ")
        except (EOFError, KeyboardInterrupt):
            output_fn("")
            return 0
        if not isinstance(message, str):
            output_fn("Yuki: Input must be text.")
            continue
        command = message.strip()
        lowered = command.lower()
        if lowered in {"/quit", "/exit"}:
            return 0
        if lowered == "/help":
            output_fn(
                "Commands: /new, /list, /use ID, /history, "
                "/memory context status|enable|disable, /quit."
            )
            continue
        if lowered == "/new":
            current = conversations.create(owner_id=owner_id)
            output_fn("Yuki: Started a new conversation.")
            continue
        if lowered == "/list":
            listed = conversations.list(owner_id=owner_id, limit=50)
            if not listed:
                output_fn("Yuki: No saved conversations.")
            for item in listed:
                marker = "*" if item["conversation_id"] == current["conversation_id"] else " "
                output_fn(f"{marker} {item['conversation_id']}  {item.get('title', 'Conversation')}")
            continue
        if lowered == "/history":
            history = conversations.history(
                owner_id=owner_id, conversation_id=current["conversation_id"], limit=20,
            )
            if not history:
                output_fn("Yuki: This conversation is empty.")
            for item in history:
                speaker = "You" if item["role"] == "user" else "Yuki"
                output_fn(f"{speaker}> {item['content']}")
            continue
        if lowered.startswith("/use "):
            requested = command[5:].strip()
            listed = conversations.list(owner_id=owner_id, limit=50)
            selected = next(
                (item for item in listed if item["conversation_id"] == requested), None
            )
            if selected is None:
                output_fn("Yuki: Conversation not found.")
            else:
                current = selected
                output_fn("Yuki: Switched conversation.")
            continue
        if lowered == "/memory context status":
            consent = getattr(runtime, "memory_consent_store", None)
            if consent is None:
                output_fn("Yuki: Memory context controls are unavailable in this runtime.")
            else:
                try:
                    enabled = consent.is_enabled(owner_id)
                    output_fn(
                        "Yuki: Saved memory context is enabled."
                        if enabled else
                        "Yuki: Saved memory context is disabled."
                    )
                except Exception as exc:
                    output_fn(f"Yuki: Memory consent is unavailable ({type(exc).__name__}).")
            continue
        if lowered == "/memory context enable":
            consent = getattr(runtime, "memory_consent_store", None)
            if consent is None:
                output_fn("Yuki: Memory context controls are unavailable in this runtime.")
                continue
            try:
                decision = input_fn("Allow Yuki to retrieve saved memory in future replies? [y/N] ")
            except (EOFError, KeyboardInterrupt):
                decision = ""
            if not isinstance(decision, str) or decision.strip().lower() not in {"y", "yes"}:
                output_fn("Yuki: Memory context remains disabled.")
                continue
            try:
                consent.set_enabled(owner_id, True)
                output_fn("Yuki: Saved memory context enabled.")
            except Exception as exc:
                output_fn(f"Yuki: Memory consent was not changed ({type(exc).__name__}).")
            continue
        if lowered == "/memory context disable":
            consent = getattr(runtime, "memory_consent_store", None)
            if consent is None:
                output_fn("Yuki: Memory context controls are unavailable in this runtime.")
                continue
            try:
                consent.set_enabled(owner_id, False)
                output_fn("Yuki: Saved memory context disabled. Existing notes were not deleted.")
            except Exception as exc:
                output_fn(f"Yuki: Memory consent was not changed ({type(exc).__name__}).")
            continue
        if lowered.startswith("/"):
            output_fn("Yuki: Unknown command. Type /help.")
            continue
        if not command:
            continue

        try:
            result = conversations.reply(
                owner_id=owner_id,
                conversation_id=current["conversation_id"],
                user_text=command,
                request_id=str(uuid.uuid4()),
                expected_version=current["version"],
                tools=[],
            )
            current["version"] = result["version"]
            output_fn("Yuki> " + result["answer"])
            if result["status"] not in {"completed", "replayed"}:
                output_fn(f"Yuki: Turn status: {result['status']}.")
        except KeyboardInterrupt:
            # The service releases its generation lease while unwinding. Its
            # durable running record is reconciled on the next turn, without
            # replaying a request that may have reached a provider or tool.
            output_fn("Yuki: Generation interrupted. The incomplete turn will be reconciled before your next message.")
            continue
        except Exception as exc:
            output_fn(f"Yuki: Conversation failed ({type(exc).__name__}).")
            return 4


def _provider_health_snapshot(runtime):
    """Return health telemetry without masking the primary provider-test result."""
    if runtime is None:
        return None, False
    try:
        return runtime.provider_health(), False
    except Exception:
        # Health storage is diagnostic. Its failure must not crash the CLI or
        # convert a successful live inference probe into an unhandled exception.
        return None, True


def run_cli(
    argv: Sequence[str] | None = None,
    *,
    config_loader: Callable = load_config,
    provider_factory: Callable = create_provider,
    readiness_builder: Callable = build_readiness_report,
    provider_readiness_builder: Callable = build_provider_readiness,
    conversation_runtime_factory: Callable = build_local_conversation_runtime,
    brain_runtime_factory: Callable = build_local_brain_application_runtime,
    application_runtime_factory: Callable = build_yuki_application_runtime,
    input_fn: Callable[[str], str] = input,
    output_fn: Callable[[str], object] = print,
    password_input: Callable[[str], str] | None = None,
) -> int:
    args = build_parser().parse_args(argv)

    # Do not initialize providers, read credentials, or touch runtime state for
    # an unconfirmed switch request.
    if args.command == "ollama-select-model" and not args.confirm:
        _write_json({"status": "confirmation_required", "selection_changed": False, "model_config_changed": False}, output_fn)
        return 2

    if args.command == "provider-select" and not args.confirm:
        _write_json({
            "status": "confirmation_required",
            "selection_changed": False,
            "detail": "Review provider-catalog and provider privacy implications, then re-run with --confirm.",
        }, output_fn)
        return 2

    if args.command == "agents" and args.agent_command == "catalog":
        try:
            from automation.specialist_catalog import specialist_catalog
            profiles = [
                {
                    "agent_id": item.agent_id,
                    "name": item.name,
                    "capability": item.capability,
                    "family": item.family,
                    "focus": item.focus,
                }
                for item in specialist_catalog()
            ]
            _write_json(profiles, output_fn)
            return 0
        except Exception as exc:
            output_fn(f"Yuki specialist catalog failed ({type(exc).__name__}).")
            return 4

    if args.command == "model-verify":
        try:
            config = config_loader()
            workspace_value = config.get("workspace") if isinstance(config, dict) else None
            if not isinstance(workspace_value, (str, Path)) or not str(workspace_value).strip():
                raise ValueError("A configured local workspace is required.")
            from core.model_registry import ModelRegistry
            registry = ModelRegistry(Path(workspace_value).expanduser() / "models")
            manifest = registry.load(args.manifest)
            _write_json({
                "status": "verified",
                "verified": True,
                "model_id": manifest["model_id"],
                "version": manifest["version"],
                "family": manifest["family"],
                "origin": manifest["origin"],
                "artifact_count": len(manifest["artifacts"]),
                "activation_enabled": False,
                "inference_loaded": False,
            }, output_fn)
            return 0
        except Exception as exc:
            output_fn(f"Yuki model artifact verification failed ({type(exc).__name__}).")
            return 4

    if args.command == "skills" and args.skill_command == "route":
        try:
            from skills.routing import SkillRouter

            recommendations = SkillRouter().recommend(
                " ".join(args.task), limit=args.limit,
            )
            _write_json({
                "routing_mode": "deterministic_advisory",
                "execution_enabled": False,
                "recommendations": list(recommendations),
                "note": "Routing is advisory only; no skill or tool was invoked.",
            }, output_fn)
            return 0
        except Exception as exc:
            output_fn(f"Yuki skill routing failed ({type(exc).__name__}).")
            return 4

    if args.command == "skills" and args.skill_command == "external":
        return _run_external_skill_command(
            args, config_loader=config_loader, input_fn=input_fn, output_fn=output_fn,
        )

    if args.command == "skills" and args.skill_command == "audit":
        try:
            from core.skill_registry_audit import audit_skill_registry
            _write_json(audit_skill_registry(Path(__file__).resolve().parent), output_fn)
            return 0
        except Exception as exc:
            output_fn(f"Yuki skill registry audit failed ({type(exc).__name__}).")
            return 4

    if args.command == "skills" and args.skill_command in {"approvals", "approve", "revoke"}:
        try:
            from core.approved_skill_wiring import SkillApprovalStore
            from core.local_owner_identity import load_or_create_local_owner_id
            from skills.metadata_discovery import discover_skill_manifests

            config = config_loader()
            workspace_value = config.get("workspace") if isinstance(config, dict) else None
            if not isinstance(workspace_value, (str, Path)) or not str(workspace_value).strip():
                raise ValueError("A configured local workspace is required.")
            workspace = Path(workspace_value).expanduser()
            workspace.mkdir(parents=True, exist_ok=True)
            store = SkillApprovalStore(workspace / "skill-approvals.sqlite3")

            if args.skill_command == "approvals":
                records = store.list_approvals()
                if args.approval_command == "list":
                    _write_json(records, output_fn)
                    return 0

                candidates = discover_skill_manifests(Path(__file__).resolve().parent / "skills")
                current = {
                    (item.name, item.content_sha256): item
                    for item in candidates
                }
                current_names = {item.name for item in candidates}
                audited = []
                for record in records:
                    key = (record["name"], record["manifest_sha256"])
                    if record["revoked"]:
                        status = "revoked"
                    elif key in current:
                        status = "approved_current_manifest"
                    elif record["name"] in current_names:
                        status = "stale_manifest_digest"
                    else:
                        status = "manifest_not_found"
                    audited.append({**record, "status": status})
                _write_json({
                    "execution_enabled": False,
                    "approval_count": len(audited),
                    "approvals": audited,
                }, output_fn)
                return 0

            if args.skill_command == "approve":
                candidates = discover_skill_manifests(Path(__file__).resolve().parent / "skills")
                matches = [item for item in candidates if item.name == args.name]
                if len(matches) != 1:
                    output_fn("Yuki: Skill name must match exactly one current manifest.")
                    return 2
                candidate = matches[0]
                output_fn(
                    f"Review manifest {candidate.manifest_path} "
                    f"(sha256 {candidate.content_sha256})"
                )
                output_fn(
                    "Approval records this manifest digest only. It does not trust, "
                    "import, register, or execute the skill."
                )
                confirmation = input_fn("Approve this exact manifest digest? [y/N] ")
                if not isinstance(confirmation, str) or confirmation.strip().lower() not in {"y", "yes"}:
                    output_fn("Yuki: Skill manifest approval cancelled.")
                    return 2
                store.approve(
                    candidate,
                    approved_by=load_or_create_local_owner_id(workspace),
                )
                _write_json({
                    "name": candidate.name,
                    "manifest_sha256": candidate.content_sha256,
                    "status": "approved_manifest_only",
                    "execution_enabled": False,
                }, output_fn)
                return 0

            changed = store.revoke(args.name, args.sha256)
            _write_json({
                "name": args.name,
                "manifest_sha256": args.sha256,
                "revoked": changed,
            }, output_fn)
            return 0 if changed else 2
        except Exception as exc:
            output_fn(f"Yuki skill approval operation failed ({type(exc).__name__}).")
            return 4

    if args.command == "skills" and args.skill_command == "manifests":
        try:
            from skills.metadata_discovery import discover_skill_manifests
            candidates = discover_skill_manifests(Path(__file__).resolve().parent / "skills")
            _write_json({
                "discovery_mode": "json_manifest_metadata_only",
                "execution_enabled": False,
                "candidates": [
                    {
                        "name": item.name,
                        "description": item.description,
                        "risk": item.risk,
                        "permissions": list(item.permissions),
                        "manifest": item.manifest_path,
                        "entrypoint": item.entrypoint,
                        "manifest_sha256": item.content_sha256,
                        "status": "pending_review",
                    }
                    for item in candidates
                ],
                "count": len(candidates),
            }, output_fn)
            return 0
        except Exception as exc:
            output_fn(f"Yuki skill manifest discovery failed ({type(exc).__name__}).")
            return 4

    if args.command == "skills" and args.skill_command == "scan":
        try:
            from skills.skill_catalog import discover_skill_candidates
            report = discover_skill_candidates(Path(__file__).resolve().parent / "skills")
            payload = {
                "discovery_mode": "static_ast_no_import",
                "candidates": [
                    {
                        "module": item.module,
                        "class_names": list(item.class_names),
                        "declared_names": list(item.declared_names),
                        "has_execute_method": item.has_execute_method,
                    }
                    for item in report.candidates
                ],
                "skipped": list(report.skipped),
                "failed": list(report.failed),
            }
            _write_json(payload, output_fn)
            return 0
        except Exception as exc:
            output_fn(f"Yuki skill scan failed ({type(exc).__name__}).")
            return 4

    if args.command == "capabilities":
        try:
            from core.capabilities import capability_readiness
            _write_json(capability_readiness(repository_root=Path(__file__).resolve().parent), output_fn)
            return 0
        except Exception as exc:
            output_fn(f"Yuki capability inventory failed ({type(exc).__name__}).")
            return 4

    if args.command == "learning":
        if args.learning_command == "delete" and not args.confirm:
            _write_json({"status": "confirmation_required", "deleted": False}, output_fn)
            return 2
        if (args.learning_command == "consent"
                and args.learning_consent_command in {"enable", "disable"}
                and not args.confirm):
            _write_json({
                "status": "confirmation_required",
                "consent_changed": False,
                "scope": args.scope,
                "requested": args.learning_consent_command,
            }, output_fn)
            return 2
        try:
            config = config_loader()
            workspace_value = config.get("workspace") if isinstance(config, dict) else None
            if not isinstance(workspace_value, (str, Path)) or not str(workspace_value).strip():
                raise ValueError("A configured local workspace is required.")
            from core.portable_paths import ensure_private_directory
            from core.local_owner_identity import load_or_create_local_owner_id
            workspace = ensure_private_directory(Path(workspace_value).expanduser().absolute())
            owner_id = load_or_create_local_owner_id(workspace)
            from learning.consent import OwnerLearningService
            service = OwnerLearningService(workspace / "owner-learning", owner_id)
            if args.learning_command == "status":
                _write_json({"status": "ok", "consent": service.status()}, output_fn)
                return 0
            if args.learning_command == "summary":
                _write_json({"status": "ok", **service.summary()}, output_fn)
                return 0
            if args.learning_command == "insights":
                from learning.insight_engine import analyze_experience_summary
                summary = service.summary()
                insights = analyze_experience_summary(summary)
                _write_json({
                    "status": "ok",
                    "mode": "deterministic_advisory",
                    "execution_enabled": False,
                    "insights": [asdict(item) for item in insights],
                    "note": "Recommendations are aggregate-only; no skill, code or model is changed.",
                }, output_fn)
                return 0
            if args.learning_command == "delete":
                service.delete_history()
                _write_json({"status": "deleted", "deleted": True}, output_fn)
                return 0
            if args.learning_command == "consent":
                if args.learning_consent_command == "status":
                    _write_json({"status": "ok", "consent": service.status()}, output_fn)
                    return 0
                scope = {
                    "local-learning": "local_learning",
                    "model-training": "model_training",
                }[args.scope]
                enabled = args.learning_consent_command == "enable"
                consent = service.set_consent(scope, enabled)
                _write_json({
                    "status": "updated",
                    "consent_changed": True,
                    "consent": consent,
                    "note": "Local learning and model training are separate permissions. No training job is started by changing consent.",
                }, output_fn)
                return 0
            return 2
        except Exception as exc:
            output_fn(f"Yuki learning operation failed ({type(exc).__name__}).")
            return 4

    if args.command == "memory":
        if args.memory_command == "delete" and not args.confirm:
            _write_json({
                "status": "confirmation_required",
                "deleted": False,
                "memory_id": args.memory_id,
            }, output_fn)
            return 2
        if args.memory_command == "context" and args.memory_context_command in {"enable", "disable"} and not args.confirm:
            _write_json({
                "status": "confirmation_required",
                "context_enabled": None,
                "requested": args.memory_context_command,
            }, output_fn)
            return 2
        try:
            config = config_loader()
            workspace_value = config.get("workspace") if isinstance(config, dict) else None
            if not isinstance(workspace_value, (str, Path)) or not str(workspace_value).strip():
                raise ValueError("A configured local workspace is required.")
            workspace = Path(workspace_value).expanduser()
            workspace.mkdir(parents=True, exist_ok=True)
            from core.local_owner_identity import load_or_create_local_owner_id
            from companion.memory import MemoryConsentStore, OwnerMemoryContextFactory
            owner_id = load_or_create_local_owner_id(workspace)
            consent_store = MemoryConsentStore(workspace / "memory-consent.json")
            if args.memory_command == "context":
                if args.memory_context_command == "status":
                    enabled = consent_store.is_enabled(owner_id)
                else:
                    enabled = args.memory_context_command == "enable"
                    consent_store.set_enabled(owner_id, enabled)
                _write_json({
                    "status": "ok",
                    "context_enabled": enabled,
                    "note": "Saved notes are never included in conversation context unless this setting is enabled.",
                }, output_fn)
                return 0
            memory_factory = OwnerMemoryContextFactory(
                workspace / "owner-memory", consent_for_owner=consent_store.is_enabled,
            )
            store = memory_factory.store_for_owner(owner_id)
            if args.memory_command == "add":
                item = store.add(" ".join(args.text), category=args.category)
                _write_json({"status": "saved", "memory": item, "context_consent_required": True}, output_fn)
                return 0
            if args.memory_command == "list":
                _write_json({"status": "ok", "memories": store.list(limit=args.limit)}, output_fn)
                return 0
            if args.memory_command == "delete":
                deleted = store.delete(args.memory_id)
                _write_json({"status": "deleted" if deleted else "not_found", "deleted": deleted,
                             "memory_id": args.memory_id}, output_fn)
                return 0 if deleted else 1
            return 2
        except Exception as exc:
            output_fn(f"Yuki memory operation failed ({type(exc).__name__}).")
            return 4

    if args.command == "auth" and args.auth_command == "bootstrap-admin":
        try:
            root = prepare_private_desktop_root(desktop_data_root())
            auth_service = BuiltInAuthService(str(root / "auth.sqlite3"))
            username = input_fn("Choose Yuki owner username: ").strip()
            read_password = password_input or getpass
            password = read_password("Choose a strong Yuki owner password: ")
            confirmation = read_password("Confirm Yuki owner password: ")
            if password != confirmation:
                output_fn("Yuki owner setup cancelled: passwords did not match.")
                return 2
            auth_service.bootstrap_admin(username, password)
            output_fn("Yuki owner account created. Launch Yuki Desktop to sign in.")
            return 0
        except Exception as exc:
            output_fn(f"Yuki owner setup failed ({type(exc).__name__}).")
            return 2

    if args.command == "setup":
        return run_provider_setup(input_fn=input_fn, output_fn=output_fn)

    if args.command == "web":
        from api.launcher import main as run_web
        return int(run_web())

    if args.command == "desktop":
        from ui.desktop.launch import run as run_desktop
        return int(run_desktop())

    if args.command == "doctor":
        report = readiness_builder().to_dict()
        try:
            report["provider"] = provider_readiness_builder(config_loader())
        except Exception as exc:
            report["provider"] = {
                "provider": "unknown",
                "status": "configuration_error",
                "verified": False,
                "detail": f"Configuration could not be loaded ({type(exc).__name__}).",
            }
        blocking_reasons = []
        provider_status = report["provider"].get("status")
        if provider_status in {"configuration_error", "invalid_configuration"}:
            blocking_reasons.append("provider_configuration_invalid")
        elif args.strict and provider_status != "configured":
            blocking_reasons.append("provider_setup_required")
        report["readiness_gate"] = {
            "mode": "strict" if args.strict else "informational",
            "passed": not blocking_reasons,
            "blocking_reasons": blocking_reasons,
            "provider_inference_verified": report["provider"].get("verified") is True,
        }
        _write_json(report, output_fn)
        return 2 if blocking_reasons else 0

    if args.command == "brain":
        runtime = None
        try:
            config = config_loader()
            runtime = (
                application_runtime_factory(config)
                if brain_runtime_factory is build_local_brain_application_runtime
                else brain_runtime_factory(config)
            )
            if args.brain_command == "plan":
                result = runtime.brain.create_plan(
                    args.goal, idempotency_key=args.request_id,
                )
                payload = asdict(result)
            elif args.brain_command == "status":
                result = runtime.brain.get_plan(args.plan_id)
                payload = asdict(result)
            elif args.brain_command == "tasks" and args.task_command == "list":
                summaries = runtime.workers.runtime.list_task_summaries(
                    actor_id=runtime.workers.operator_actor_id,
                    state=args.state,
                    limit=args.limit,
                )
                payload = [asdict(item) for item in summaries]
            elif args.brain_command == "tasks" and args.task_command == "approve":
                confirmation = input_fn(
                    f"Approve task {args.task_id} at version {args.version}? [y/N] "
                )
                if not isinstance(confirmation, str) or confirmation.strip().lower() not in {"y", "yes"}:
                    output_fn("Yuki: Task approval cancelled.")
                    return 2
                record = runtime.workers.runtime.approve(
                    actor_id=runtime.workers.operator_actor_id,
                    task_id=args.task_id,
                    session_id=runtime.workers.approval_session_id,
                    expected_version=args.version,
                )
                payload = {
                    "task_id": record.task_id,
                    "state": record.state,
                    "version": record.version,
                    "approval": "recorded",
                }
            else:
                confirmation = input_fn(
                    "Run one bounded specialist worker cycle for approved tasks? [y/N] "
                )
                if not isinstance(confirmation, str) or confirmation.strip().lower() not in {"y", "yes"}:
                    output_fn("Yuki: Worker cycle cancelled.")
                    return 2
                report = runtime.workers.supervisor.run_cycle()
                payload = {
                    "recovered_task_ids": list(report.recovered_task_ids),
                    "processed_count": report.processed_count,
                    "succeeded_count": report.succeeded_count,
                    "failed_count": report.failed_count,
                    "idle": report.idle,
                    "max_tasks_per_cycle": runtime.workers.supervisor.max_tasks_per_cycle,
                    "max_workers": runtime.workers.supervisor.max_workers,
                }
            _write_json(payload, output_fn)
            return 0
        except Exception as exc:
            output_fn(f"Yuki Brain request failed ({type(exc).__name__}).")
            return 4
        finally:
            if runtime is not None:
                try:
                    runtime.close()
                except Exception:
                    output_fn("Yuki: Brain runtime cleanup failed.")

    if args.command == "chat":
        runtime = None
        try:
            config = config_loader()
            runtime = (
                application_runtime_factory(config)
                if conversation_runtime_factory is build_local_conversation_runtime
                else conversation_runtime_factory(config)
            )
            return _run_persistent_chat(runtime, input_fn=input_fn, output_fn=output_fn)
        except Exception as exc:
            output_fn(f"Yuki could not initialize persistent chat ({type(exc).__name__}).")
            return 2
        finally:
            if runtime is not None:
                try:
                    runtime.close()
                except Exception:
                    output_fn("Yuki: Chat storage could not close cleanly.")

    provider_runtime = None
    legacy_provider = None
    try:
        config = config_loader()
        if provider_factory is create_provider:
            workspace = Path(config.get("workspace", ".")).expanduser()
            provider_runtime = build_provider_application_runtime(
                config, state_path=workspace / "provider-selection.json",
            )
            provider = provider_runtime.adapter.provider
        else:
            # Preserve the explicit provider-factory seam used by embedders and
            # tests; normal packaged CLI startup always uses the shared runtime.
            legacy_provider = provider_factory(config)
            provider = legacy_provider
    except Exception as exc:
        output_fn(f"Yuki could not initialize the configured provider ({type(exc).__name__}).")
        return 2

    try:
        if args.command == "ollama-models":
            list_models = getattr(provider, "list_models", None)
            if not callable(list_models):
                _write_json({
                    "provider": type(provider).__name__,
                    "status": "unsupported",
                    "detail": "The selected provider does not expose local Ollama model discovery.",
                }, output_fn)
                return 2
            try:
                models = list_models()
            except Exception as exc:
                _write_json({
                    "provider": type(provider).__name__,
                    "status": "discovery_failed",
                    "error_type": type(exc).__name__,
                }, output_fn)
                return 3
            _write_json({
                "provider": type(provider).__name__,
                "status": "ok",
                "models": models,
                "selection_changed": False,
                "pull_performed": False,
            }, output_fn)
            return 0

        if args.command == "ollama-select-model":
            if provider_runtime is None or provider_runtime.selected_provider_id != "ollama":
                _write_json({
                    "status": "wrong_provider",
                    "selection_changed": False,
                    "model_config_changed": False,
                    "detail": "Select the Ollama provider first; model selection never switches providers.",
                }, output_fn)
                return 3
            list_models = getattr(provider, "list_models", None)
            if not callable(list_models):
                _write_json({"status": "unsupported", "selection_changed": False,
                             "model_config_changed": False}, output_fn)
                return 3
            try:
                installed = list_models()
            except Exception as exc:
                _write_json({"status": "discovery_failed", "error_type": type(exc).__name__,
                             "selection_changed": False, "model_config_changed": False}, output_fn)
                return 3
            if args.model not in installed:
                _write_json({
                    "status": "model_not_installed",
                    "selection_changed": False,
                    "model_config_changed": False,
                    "detail": "Choose an exact identifier from ollama-models. No model was downloaded.",
                }, output_fn)
                return 2
            try:
                target = save_provider_preferences(config_path(), "ollama", args.model)
            except Exception as exc:
                _write_json({
                    "status": "configuration_write_failed",
                    "error_type": type(exc).__name__,
                    "selection_changed": False,
                    "model_config_changed": False,
                }, output_fn)
                return 4
            _write_json({
                "status": "selected",
                "provider": "ollama",
                "model": args.model,
                "config_path": str(target),
                "model_config_changed": True,
                "selection_changed": False,
                "restart_required": True,
                "pull_performed": False,
            }, output_fn)
            return 0

        if args.command == "provider-select":
            if provider_runtime is None:
                _write_json({
                    "status": "unavailable",
                    "selection_changed": False,
                    "detail": "Provider switching requires the shared provider runtime.",
                }, output_fn)
                return 3
            try:
                selected = provider_runtime.select(args.provider)
            except (ValueError, RuntimeError) as exc:
                _write_json({
                    "status": "selection_rejected",
                    "error_type": type(exc).__name__,
                    "selection_changed": False,
                }, output_fn)
                return 4
            _write_json({
                "status": "selected",
                "provider": selected.get("name"),
                "privacy": selected.get("privacy"),
                "selection_changed": True,
                "note": "No model was downloaded. No conversation history was transferred.",
            }, output_fn)
            return 0

        if args.command == "provider-catalog":
            if provider_runtime is None:
                _write_json({
                    "status": "unavailable",
                    "providers": [],
                    "detail": "Provider catalog requires the shared provider runtime.",
                }, output_fn)
                return 3
            try:
                entries = provider_runtime.catalog()
            except Exception as exc:
                _write_json({
                    "status": "catalog_failed",
                    "error_type": type(exc).__name__,
                    "providers": [],
                }, output_fn)
                return 4
            # Catalog output is advisory. It never changes selection, contacts
            # providers beyond the catalog's readiness checks, or stores secrets.
            _write_json({
                "status": "ok",
                "selected_provider": provider_runtime.selected_provider_id,
                "selection_changed": False,
                "providers": entries,
            }, output_fn)
            return 0

        if args.command == "provider-test":
            probe_store_error = False
            try:
                if not provider.is_available():
                    if provider_runtime is not None:
                        try:
                            provider_runtime.record_provider_probe(available=False)
                        except Exception:
                            probe_store_error = True
                    health, health_error = _provider_health_snapshot(provider_runtime)
                    _write_json({
                        "provider": type(provider).__name__,
                        "status": "unavailable",
                        "verified": False,
                        "health": health,
                        "health_store_error": probe_store_error or health_error,
                    }, output_fn)
                    return 3
                # Explicit, fixed probe; never display or persist model output.
                answer = provider.generate("Reply with exactly: YUKI_CONNECTION_OK")
                if not isinstance(answer, str) or not answer.strip():
                    raise RuntimeError("empty response")
            except Exception as exc:
                if provider_runtime is not None:
                    try:
                        provider_runtime.record_provider_probe(available=False)
                    except Exception:
                        probe_store_error = True
                health, health_error = _provider_health_snapshot(provider_runtime)
                _write_json({
                    "provider": type(provider).__name__,
                    "status": "request_failed",
                    "error_type": type(exc).__name__,
                    "verified": False,
                    "health": health,
                    "health_store_error": probe_store_error or health_error,
                }, output_fn)
                return 4
            if provider_runtime is not None:
                try:
                    provider_runtime.record_provider_probe(available=True)
                except Exception:
                    probe_store_error = True
            health, health_error = _provider_health_snapshot(provider_runtime)
            _write_json({
                "provider": type(provider).__name__,
                "status": "connection_verified",
                "verified": True,
                "health": health,
                "health_store_error": probe_store_error or health_error,
            }, output_fn)
            return 0

        if args.command == "provider-status":
            available = False
            try:
                available = bool(provider.is_available())
            except Exception:
                pass
            availability_scope = getattr(provider, "availability_scope", "provider_defined")
            if not available:
                status = "unavailable"
            elif availability_scope == "executable_installed_only":
                status = "installed_authentication_unverified"
            elif availability_scope == "api_key_present_only":
                status = "configured_connection_unverified"
            else:
                status = "ready"
            health, health_store_error = _provider_health_snapshot(provider_runtime)
            _write_json({
                "provider": type(provider).__name__,
                "available": available,
                "availability_scope": availability_scope,
                "status": status,
                "live_probe": health,
                "health_store_error": health_store_error,
            }, output_fn)
            return 0 if status == "ready" else 3

        if args.command == "ask":
            answer, status = _safe_ask(provider, args.prompt)
            output_fn(answer)
            return status

        return 2
    finally:
        try:
            if provider_runtime is not None:
                provider_runtime.close()
            else:
                close = getattr(legacy_provider, "close", None)
                if callable(close):
                    close()
        except Exception:
            output_fn("Yuki: Provider cleanup failed.")

def main() -> int:
    try:
        return run_cli()
    except SystemExit as exc:
        return int(exc.code or 0)


if __name__ == "__main__":
    raise SystemExit(main())
