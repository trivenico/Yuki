"""Thin CLI entry point for Yuki's provider, diagnostics and persistent chat."""
from __future__ import annotations

import argparse
from dataclasses import asdict
import importlib.util
import json
import uuid
from getpass import getpass
from pathlib import Path
from collections.abc import Callable, Sequence

from core.config import load_config
from core.local_cli_runtime import build_local_conversation_runtime
from core.portable_paths import desktop_data_root
from core.auth import BuiltInAuthService
from ui.desktop.storage import prepare_private_desktop_root
from core.readiness import build_readiness_report
from core.provider_readiness import build_provider_readiness
from providers.factory import create_provider
from core.provider_setup import run_provider_setup


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="yuki", description="Yuki AI assistant")
    sub = parser.add_subparsers(dest="command", required=True)

    release = sub.add_parser("release", help="Inspect conservative production release acceptance")
    release_commands = release.add_subparsers(dest="release_command", required=True)
    release_commands.add_parser("gate", help="Print unverified production release evidence requirements")

    security = sub.add_parser("security", help="Manage local security prerequisites")
    security_commands = security.add_subparsers(dest="security_command", required=True)
    inference_keys = security_commands.add_parser("inference-keys", help="Manage OS-keyring keys for encrypted inference storage")
    key_commands = inference_keys.add_subparsers(dest="key_command", required=True)
    key_commands.add_parser("initialize", help="Explicitly initialize inference encryption keys in the OS credential store")
    key_commands.add_parser("status", help="Show non-secret inference key readiness metadata")

    doctor = sub.add_parser("doctor", help="Report local runtime and selected-provider setup readiness")
    doctor.add_argument("--strict", action="store_true", help="Return non-zero when provider setup is incomplete")
    sub.add_parser("setup", help="Choose a provider and save non-secret preferences")
    sub.add_parser("provider-status", help="Check the configured provider")
    sub.add_parser("provider-test", help="Send a minimal live request to verify provider connectivity")

    ask = sub.add_parser("ask", help="Send one prompt to the configured provider")
    ask.add_argument("prompt", help="Prompt text")

    sub.add_parser("chat", help="Start persistent local conversation chat")
    memory = sub.add_parser("memory", help="Manage explicit-consent encrypted local memory")
    memory_commands = memory.add_subparsers(dest="memory_command", required=True)
    memory_consent = memory_commands.add_parser("consent", help="Control local memory retrieval consent")
    memory_consent_commands = memory_consent.add_subparsers(dest="memory_consent_command", required=True)
    for action in ("status", "enable", "disable"):
        memory_consent_commands.add_parser(action)
    memory_remember = memory_commands.add_parser("remember", help="Explicitly save a memory note")
    memory_remember.add_argument("text")
    memory_remember.add_argument("--category", choices=("note", "preference", "lesson"), default="note")
    memory_list = memory_commands.add_parser("list", help="List saved local memory notes")
    memory_list.add_argument("--limit", type=int, default=50)
    memory_forget = memory_commands.add_parser("forget", help="Delete one saved memory note")
    memory_forget.add_argument("memory_id")
    awareness = sub.add_parser("awareness", help="Show a bounded, read-only operational awareness snapshot")
    awareness.add_argument("--goal", default="", help="Optional current goal to include in the snapshot")
    awareness.add_argument("--limit", type=int, default=50, help="Maximum task summaries to inspect (1-100)")
    sub.add_parser("web", help="Start the authenticated local web/API surface")
    skills = sub.add_parser("skills", help="Manage local and external skills")
    skill_commands = skills.add_subparsers(dest="skill_command", required=True)
    external = skill_commands.add_parser("external", help="Manage quarantined third-party skill metadata")
    external_commands = external.add_subparsers(dest="external_command", required=True)
    stage = external_commands.add_parser("stage", help="Stage an untrusted skill pack in quarantine")
    stage.add_argument("source_file")
    stage.add_argument("--id", required=True, dest="skill_id")
    stage.add_argument("--repository", required=True)
    stage.add_argument("--source-path", required=True)
    stage.add_argument("--commit", required=True)
    stage.add_argument("--license", default="UNKNOWN", dest="license_id")
    add = external_commands.add_parser("add", help="Fetch one public GitHub SKILL.md at a verified immutable commit")
    add.add_argument("repository", help="GitHub repository in OWNER/REPO form")
    add.add_argument("--path", required=True, dest="source_path", help="Exact repository path to SKILL.md")
    add.add_argument("--commit", required=True, help="Full immutable 40-character Git commit SHA")
    add.add_argument("--id", required=True, dest="skill_id", help="Local catalog identifier")
    add.add_argument("--license", dest="license_id", help="License identifier confirmed by the owner")
    listing = external_commands.add_parser("list")
    listing.add_argument("--state", choices=("quarantined", "reviewed", "enabled", "disabled", "revoked"))
    show = external_commands.add_parser("show")
    show.add_argument("skill_id")
    inspect = external_commands.add_parser("inspect")
    inspect.add_argument("skill_id")
    compatibility = external_commands.add_parser(
        "compatibility", help="Assess declared runtime requirements without executing or installing anything"
    )
    compatibility.add_argument("skill_id")
    update = external_commands.add_parser(
        "update", help="Update from a local file or a verified immutable GitHub SKILL.md and return it to quarantine"
    )
    update.add_argument("source_file", nargs="?", help="Local SKILL.md or skill-pack file; omit for a pinned GitHub update")
    update.add_argument("--id", required=True, dest="skill_id")
    update.add_argument("--repository", help="GitHub OWNER/REPO provenance")
    update.add_argument("--source-path", dest="source_path", help="Exact repository path to SKILL.md")
    update.add_argument("--commit", help="Full immutable 40-character Git commit SHA")
    update.add_argument("--license", default=None, dest="license_id", help="License identifier confirmed by the owner")
    remove = external_commands.add_parser("remove", help="Remove imported instructions while retaining a provenance tombstone")
    remove.add_argument("skill_id")
    for command in ("review", "enable", "disable", "revoke"):
        subcommand = external_commands.add_parser(command)
        subcommand.add_argument("skill_id")

    packs = skill_commands.add_parser("packs", help="Inspect installed data-only skill packs")
    pack_commands = packs.add_subparsers(dest="pack_command", required=True)
    dependency_plan = pack_commands.add_parser(
        "dependencies", help="Plan installed skill dependencies without installing or executing anything"
    )
    dependency_plan.add_argument("skill_name")

    agents = sub.add_parser("agents", help="Inspect registered Yuki specialist profiles")
    agent_commands = agents.add_subparsers(dest="agent_command", required=True)
    catalog = agent_commands.add_parser("catalog", help="Inspect the built-in specialist catalog")
    catalog_commands = catalog.add_subparsers(dest="catalog_command", required=True)
    catalog_commands.add_parser("list", help="List all bounded specialist profiles")
    agent_commands.add_parser("readiness", help="Report evidence-backed capability readiness without executing agents")
    spec = agent_commands.add_parser("spec", help="Validate declarative specialist execution specifications")
    spec_commands = spec.add_subparsers(dest="agent_spec_command", required=True)
    spec_validate = spec_commands.add_parser("validate", help="Validate a JSON execution-spec dependency graph")
    spec_validate.add_argument("spec_file", help="Path to a JSON array containing 1-64 execution specs")

    brain = sub.add_parser("brain", help="Plan and inspect supervised specialist work")
    brain_commands = brain.add_subparsers(dest="brain_command", required=True)
    brain_plan = brain_commands.add_parser("plan", help="Create a durable plan; does not execute tasks")
    brain_plan.add_argument("goal", help="Goal to decompose into bounded specialist tasks")
    brain_plan.add_argument("--request-id", help="Stable idempotency key for retrying the same plan request")
    brain_evolve = brain_commands.add_parser(
        "evolve", help="Create an approval-bound self-improvement proposal without dispatch"
    )
    brain_evolve.add_argument("objective", help="Bounded objective for a proposed improvement")
    brain_evolve.add_argument("--request-id", help="Stable idempotency key for retrying the same proposal")
    brain_status = brain_commands.add_parser("status", help="Inspect one persisted Brain plan")
    brain_status.add_argument("plan_id")
    brain_tasks = brain_commands.add_parser("tasks", help="Inspect durable specialist tasks")
    brain_task_commands = brain_tasks.add_subparsers(dest="brain_task_command", required=True)
    brain_task_list = brain_task_commands.add_parser("list", help="List authorized, redacted task summaries")
    brain_task_list.add_argument("--limit", type=int, default=50, help="Maximum summaries to return (1-100)")

    learning = sub.add_parser("learning", help="Manage owner-controlled local learning")
    learning_commands = learning.add_subparsers(dest="learning_command", required=True)
    consent = learning_commands.add_parser("consent", help="Inspect or change local learning consent")
    consent_commands = consent.add_subparsers(dest="consent_command", required=True)
    consent_commands.add_parser("status", help="Show current owner learning consent")
    consent_commands.add_parser("enable", help="Enable local task-feedback learning after confirmation")
    consent_commands.add_parser("disable", help="Revoke local learning consent and erase its local ledger")
    reconcile = learning_commands.add_parser("reconcile", help="Replay bounded consent-eligible task outcomes")
    reconcile.add_argument("--limit", type=int, default=100, help="Maximum task events to inspect (1-100)")

    proposals = learning_commands.add_parser("proposals", help="Review consented, evidence-backed learning proposals")
    proposal_commands = proposals.add_subparsers(dest="proposal_command", required=True)
    proposal_commands.add_parser("list", help="List pending owner-scoped proposals")
    generate_proposals = proposal_commands.add_parser("generate", help="Generate advisory proposals from aggregate task evidence")
    generate_proposals.add_argument("--min-samples", type=int, default=5)
    generate_proposals.add_argument("--failure-threshold", type=float, default=0.4)
    dismiss_proposal = proposal_commands.add_parser("dismiss", help="Dismiss a pending proposal after confirmation")
    dismiss_proposal.add_argument("proposal_id")

    intelligence = sub.add_parser("intelligence", help="Inspect measurable intelligence foundations")
    intelligence_commands = intelligence.add_subparsers(dest="intelligence_command", required=True)
    intelligence_commands.add_parser("status", help="Show read-only provider and intelligence foundation status")
    intelligence_commands.add_parser("benchmarks", help="Show unscored capability dimensions and evidence requirements")

    device_agent = sub.add_parser(
        "device-agent", help="Run the paired-device heartbeat client (no remote task execution)"
    )
    device_agent.add_argument(
        "--endpoint", default=None,
        help="Yuki API base URL (or set YUKI_DEVICE_ENDPOINT)",
    )
    device_agent.add_argument("--interval", type=int, default=30)
    device_agent.add_argument("--once", action="store_true")
    device_agent.add_argument(
        "--sequence-file", default=None,
        help="Private persistent sequence file (or set YUKI_DEVICE_SEQUENCE_FILE)",
    )

    device_agent.add_argument("--device-id", default=None, help="Paired device ID stored in the native OS vault")

    device_credentials = sub.add_parser(
        "device-credentials", help="Manage paired-device credentials in the native OS vault"
    )
    device_credential_commands = device_credentials.add_subparsers(
        dest="device_credentials_command", required=True,
    )
    device_credential_store = device_credential_commands.add_parser("store")
    device_credential_store.add_argument("--device-id", required=True)
    device_credential_store.add_argument("--replace", action="store_true")
    device_credential_remove = device_credential_commands.add_parser("remove")
    device_credential_remove.add_argument("--device-id", required=True)

    auth = sub.add_parser("auth", help="Manage the local Yuki owner account and shared desktop session")
    auth_commands = auth.add_subparsers(dest="auth_command", required=True)
    auth_commands.add_parser("bootstrap-admin", help="Create the first local administrator account")
    auth_commands.add_parser("login", help="Sign in using the same OS-keyring session as Yuki Desktop")
    auth_commands.add_parser("logout", help="Revoke the shared OS-keyring session")
    auth_commands.add_parser("status", help="Inspect the shared authenticated session without exposing its token")
    return parser


def _write_json(value, output_fn: Callable[[str], object] = print) -> None:
    output_fn(json.dumps(value, indent=2, ensure_ascii=False, sort_keys=True))




def _build_cli_desktop_session_manager():
    """Build the same authenticated profile/session boundary used by Desktop and API."""
    from ui.desktop.auth import DesktopSessionManager, load_os_keyring

    root = prepare_private_desktop_root(desktop_data_root())
    auth_service = BuiltInAuthService(str(root / "auth.sqlite3"))
    return DesktopSessionManager(auth_service, load_os_keyring())


def _run_auth_session_command(args, *, input_fn, output_fn, password_input=None):
    try:
        manager = _build_cli_desktop_session_manager()
        if args.auth_command == "login":
            username = input_fn("Yuki username: ")
            read_password = password_input or getpass
            password = read_password("Yuki password: ")
            identity = manager.login(username, password)
            _write_json({
                "authenticated": True,
                "owner_id": identity.actor_id,
                "session_token_exposed": False,
                "session_storage": "operating_system_credential_store",
            }, output_fn)
            return 0
        if args.auth_command == "logout":
            identity = manager.current_identity()
            logged_out = manager.logout(expected_identity=identity) if identity else False
            _write_json({"authenticated": False, "session_revoked": logged_out}, output_fn)
            return 0
        if args.auth_command == "status":
            identity = manager.current_identity()
            _write_json({
                "authenticated": identity is not None,
                "owner_id": identity.actor_id if identity else None,
                "session_token_exposed": False,
                "session_storage": "operating_system_credential_store",
            }, output_fn)
            return 0
        return 2
    except Exception as exc:
        output_fn(f"Yuki authentication operation failed ({type(exc).__name__}).")
        return 4


def _external_skill_owner(workspace):
    """Prefer the shared desktop identity when a supported keyring is installed.

    A missing optional keyring package preserves legacy local-owner mode. If
    keyring is installed but its backend is unavailable or untrusted, fail
    closed rather than silently switching catalog namespaces.
    """
    try:
        keyring_spec = importlib.util.find_spec("keyring")
    except (ImportError, ValueError) as exc:
        raise RuntimeError(
            "Yuki could not safely determine whether the OS keyring is installed."
        ) from exc
    if keyring_spec is None:
        from core.local_owner_identity import load_or_create_local_owner_id
        return load_or_create_local_owner_id(workspace)
    # A discovered package that fails during import is a broken installed
    # credential backend, not an absent optional dependency. Let that failure
    # propagate rather than changing the skill catalog's owner namespace.
    import keyring  # noqa: F401
    manager = _build_cli_desktop_session_manager()
    identity = manager.current_identity()
    if identity is None:
        raise PermissionError(
            "Sign in with 'yuki auth login' before managing external skills."
        )
    return identity.actor_id

def _run_external_skill_command(args, *, config_loader, input_fn, output_fn) -> int:
    """Owner-scoped metadata lifecycle; external code is never imported or executed."""
    from core.external_skill_catalog import ExternalSkillCatalog
    from core.portable_paths import data_root, workspace_path
    try:
        config = config_loader()
        workspace_value = config.get("workspace") if isinstance(config, dict) else None
        if not isinstance(workspace_value, (str, Path)) or not str(workspace_value).strip():
            raise ValueError("configured_workspace_required")
        workspace = workspace_path(str(workspace_value))
        workspace.mkdir(parents=True, exist_ok=True)
        owner = _external_skill_owner(workspace)
        catalog = ExternalSkillCatalog(data_root() / "external_skill_catalog", owner_id=owner)
        if args.external_command == "add":
            from core.github_skill_importer import fetch_pinned_skill
            import tempfile
            repository_parts = args.repository.split("/")
            if len(repository_parts) != 2:
                raise ValueError("repository_must_be_OWNER_REPO")
            owner_name, repository_name = repository_parts
            provenance, raw = fetch_pinned_skill(
                owner_name, repository_name, args.commit, args.source_path,
            )
            with tempfile.TemporaryDirectory(prefix="yuki-skill-import-") as temporary:
                source = Path(temporary) / "SKILL.md"
                source.write_bytes(raw)
                record = catalog.stage(
                    source, skill_id=args.skill_id,
                    repository=provenance["repository"],
                    source_path=provenance["path"], commit=provenance["commit"],
                    license_id=args.license_id or provenance["pack"].get("license", "UNKNOWN"),
                    actor=owner,
                    dependency_manifest_inventory=provenance["dependency_manifest_inventory"],
                )
            _write_json({
                "skill_id": record["skill_id"],
                "trust_state": record["trust_state"],
                "content_sha256": record["source"]["content_sha256"],
                "upstream_verification": provenance["verification"],
                "verified_commit": provenance["commit"],
                "verified_blob": provenance["blob_sha"],
                "dependency_manifest_inventory": provenance["dependency_manifest_inventory"],
                "unsupported_tree_entries": provenance["unsupported_tree_entries"],
                "execution_enabled": False,
                "next_step": "Review security and license before enabling; enablement does not execute the skill.",
            }, output_fn)
            return 0
        if args.external_command == "stage":
            record = catalog.stage(args.source_file, skill_id=args.skill_id,
                repository=args.repository, source_path=args.source_path,
                commit=args.commit, license_id=args.license_id, actor=owner)
            _write_json({"skill_id": record["skill_id"], "trust_state": record["trust_state"],
                "content_sha256": record["source"]["content_sha256"], "execution_enabled": False}, output_fn)
            return 0
        if args.external_command == "list":
            _write_json({"execution_enabled": False, "records": catalog.list(trust_state=args.state)}, output_fn)
            return 0
        if args.external_command in {"show", "inspect"}:
            _write_json(catalog.get(args.skill_id), output_fn)
            return 0
        if args.external_command == "compatibility":
            from core.skill_compatibility import build_skill_compatibility_report
            record = catalog.get(args.skill_id)
            report = build_skill_compatibility_report(record)
            report["skill_id"] = record["skill_id"]
            report["content_sha256"] = record["source"]["content_sha256"]
            report["trust_state"] = record["trust_state"]
            report["execution_enabled"] = False
            _write_json(report, output_fn)
            return 0
        if args.external_command == "update":
            update_dependency_inventory = None
            update_unsupported_tree_entries = None
            confirm = input_fn(f"Replace the current source for {args.skill_id} and reset review to quarantine? [y/N] ")
            if not isinstance(confirm, str) or confirm.strip().lower() not in {"y", "yes"}:
                return 2
            if args.source_file:
                if not all((args.repository, args.source_path, args.commit)):
                    raise ValueError("local_skill_update_requires_repository_source_path_and_commit")
                record = catalog.update(
                    args.source_file, skill_id=args.skill_id, repository=args.repository,
                    source_path=args.source_path, commit=args.commit,
                    license_id=args.license_id or "UNKNOWN", confirm=True, actor=owner,
                )
            else:
                if not all((args.repository, args.source_path, args.commit)):
                    raise ValueError("github_skill_update_requires_repository_source_path_and_commit")
                from core.github_skill_importer import fetch_pinned_skill
                import tempfile
                repository_parts = args.repository.split("/")
                if len(repository_parts) != 2:
                    raise ValueError("repository_must_be_OWNER_REPO")
                provenance, raw = fetch_pinned_skill(
                    repository_parts[0], repository_parts[1], args.commit, args.source_path,
                )
                update_dependency_inventory = provenance["dependency_manifest_inventory"]
                update_unsupported_tree_entries = provenance["unsupported_tree_entries"]
                with tempfile.TemporaryDirectory(prefix="yuki-skill-update-") as temporary:
                    source = Path(temporary) / "SKILL.md"
                    source.write_bytes(raw)
                    record = catalog.update(
                        source, skill_id=args.skill_id,
                        repository=provenance["repository"], source_path=provenance["path"],
                        commit=provenance["commit"],
                        license_id=args.license_id or provenance["pack"].get("license", "UNKNOWN"),
                        confirm=True, actor=owner,
                        dependency_manifest_inventory=provenance["dependency_manifest_inventory"],
                    )
        elif args.external_command == "remove":
            confirm = input_fn(f"Remove imported instructions for {args.skill_id}? Provenance will be retained. [y/N] ")
            if not isinstance(confirm, str) or confirm.strip().lower() not in {"y", "yes"}:
                return 2
            record = catalog.remove(args.skill_id, actor=owner, confirm=True)
        elif args.external_command == "review":
            security = input_fn("Security review completed for this exact source? [y/N] ")
            license_ok = input_fn("License and usage rights verified? [y/N] ")
            note = input_fn("Review note (required, max 2000 characters): ")
            confirm = input_fn("Record review? [y/N] ")
            if any(not isinstance(v, str) or v.strip().lower() not in {"y", "yes"}
                   for v in (security, license_ok, confirm)):
                output_fn("Yuki: review not confirmed; record remains quarantined.")
                return 2
            record = catalog.review(args.skill_id, reviewer=owner, security_reviewed=True,
                license_reviewed=True, note=note, confirm=True)
        else:
            confirm = input_fn(f"Confirm {args.external_command} for {args.skill_id}? [y/N] ")
            if not isinstance(confirm, str) or confirm.strip().lower() not in {"y", "yes"}:
                return 2
            record = getattr(catalog, args.external_command)(args.skill_id, actor=owner, confirm=True)
        response = {"skill_id": record["skill_id"], "trust_state": record["trust_state"],
            "execution_enabled": False}
        if args.external_command == "update" and update_dependency_inventory is not None:
            response["dependency_manifest_inventory"] = update_dependency_inventory
            response["unsupported_tree_entries"] = update_unsupported_tree_entries
        _write_json(response, output_fn)
        return 0
    except Exception as exc:
        output_fn(f"Yuki external skill operation failed ({type(exc).__name__}).")
        return 4



def _run_learning_consent_command(args, *, config_loader, input_fn, output_fn) -> int:
    """Manage the single-user local learning ledger; model training stays disabled."""
    try:
        from automation.local_worker_runtime import LOCAL_OPERATOR_ACTOR
        from learning.service import OwnerLearningService

        config = config_loader()
        workspace_value = config.get("workspace") if isinstance(config, dict) else None
        if not isinstance(workspace_value, (str, Path)) or not str(workspace_value).strip():
            raise ValueError("configured_workspace_required")
        workspace = Path(workspace_value).expanduser()
        workspace.mkdir(parents=True, exist_ok=True)
        service = OwnerLearningService(workspace / "learning")
        if args.consent_command == "status":
            consent = service.get_consent(LOCAL_OPERATOR_ACTOR)
            _write_json({
                "owner_scope": "local_operator",
                "consent": consent,
                "model_weight_updates": False,
                "conversation_content_stored": False,
            }, output_fn)
            return 0

        enabling = args.consent_command == "enable"
        prompt = (
            "Enable local learning from task outcomes and explicit feedback? "
            "This stores minimized owner-scoped signals locally; it does not train model weights. [y/N] "
            if enabling else
            "Revoke local learning consent and erase the local learning ledger? [y/N] "
        )
        confirmation = input_fn(prompt)
        if not isinstance(confirmation, str) or confirmation.strip().lower() not in {"y", "yes"}:
            output_fn("Yuki: Learning consent was not changed.")
            return 2
        result = service.set_consent(
            LOCAL_OPERATOR_ACTOR,
            local_learning=enabling,
            model_training=False,
            confirm=True,
        )
        _write_json({
            "owner_scope": "local_operator",
            "consent": result,
            "model_weight_updates": False,
            "conversation_content_stored": False,
        }, output_fn)
        return 0
    except Exception as exc:
        output_fn(f"Yuki learning consent operation failed ({type(exc).__name__}).")
        return 4


def _run_learning_proposals_command(
    args, *, config_loader, input_fn, output_fn,
) -> int:
    """Review owner-scoped advisory proposals without initializing a provider."""
    try:
        from automation.local_worker_runtime import LOCAL_OPERATOR_ACTOR
        from learning.service import OwnerLearningService

        if (args.proposal_command == "generate" and (
            type(args.min_samples) is not int or not 1 <= args.min_samples <= 10_000
            or isinstance(args.failure_threshold, bool)
            or not isinstance(args.failure_threshold, (int, float))
            or not 0 <= args.failure_threshold <= 1
        )):
            raise ValueError("invalid_proposal_generation_options")
        config = config_loader()
        workspace_value = config.get("workspace") if isinstance(config, dict) else None
        if not isinstance(workspace_value, (str, Path)) or not str(workspace_value).strip():
            raise ValueError("configured_workspace_required")
        workspace = Path(workspace_value).expanduser()
        workspace.mkdir(parents=True, exist_ok=True)
        service = OwnerLearningService(workspace / "learning")
        consent = service.get_consent(LOCAL_OPERATOR_ACTOR)
        if consent.get("local_learning") is not True:
            output_fn("Yuki: Enable local learning consent before reviewing proposals.")
            return 3

        if args.proposal_command == "list":
            proposals = service.list_improvement_proposals(LOCAL_OPERATOR_ACTOR)
            _write_json({
                "proposals": [asdict(item) for item in proposals],
                "count": len(proposals),
                "recommendation_only": True,
                "auto_applied": False,
            }, output_fn)
            return 0
        if args.proposal_command == "generate":
            proposals = service.generate_improvement_proposals(
                LOCAL_OPERATOR_ACTOR,
                min_samples=args.min_samples,
                failure_threshold=args.failure_threshold,
            )
            _write_json({
                "proposals": [asdict(item) for item in proposals],
                "count": len(proposals),
                "recommendation_only": True,
                "auto_applied": False,
            }, output_fn)
            return 0
        if args.proposal_command == "dismiss":
            confirmation = input_fn(
                f"Dismiss learning proposal {args.proposal_id}? [y/N] "
            )
            if not isinstance(confirmation, str) or confirmation.strip().lower() not in {"y", "yes"}:
                output_fn("Yuki: Proposal was not dismissed.")
                return 2
            proposal = service.dismiss_improvement_proposal(
                LOCAL_OPERATOR_ACTOR, args.proposal_id,
            )
            _write_json({
                "proposal": asdict(proposal),
                "recommendation_only": True,
                "auto_applied": False,
            }, output_fn)
            return 0
        return 2
    except Exception as exc:
        output_fn(f"Yuki learning proposal operation failed ({type(exc).__name__}).")
        return 4


def _run_learning_reconciliation_command(args, *, config_loader, output_fn) -> int:
    """Run one explicit, bounded local reconciliation pass without initializing a provider."""
    try:
        from automation.local_worker_runtime import LOCAL_OPERATOR_ACTOR
        from automation.task_runtime import TaskRuntime
        from automation.workflow_store import WorkflowRunStore
        from learning.service import OwnerLearningService

        config = config_loader()
        workspace_value = config.get("workspace") if isinstance(config, dict) else None
        if not isinstance(workspace_value, (str, Path)) or not str(workspace_value).strip():
            raise ValueError("configured_workspace_required")
        workspace = Path(workspace_value).expanduser()
        workspace.mkdir(parents=True, exist_ok=True)
        service = OwnerLearningService(workspace / "learning")
        runtime = TaskRuntime(
            WorkflowRunStore(str(workspace / "yuki_tasks.sqlite3")),
            authorize=lambda actor, action, _task: (
                actor == LOCAL_OPERATOR_ACTOR and action == "task:learning:reconcile"
            ),
            learning_service=service,
            learning_owner_resolver=lambda _run: LOCAL_OPERATOR_ACTOR,
        )
        result = runtime.reconcile_learning_events(
            actor_id=LOCAL_OPERATOR_ACTOR, limit=args.limit,
        )
        _write_json({
            **result,
            "owner_scope": "local_operator",
            "consent": service.get_consent(LOCAL_OPERATOR_ACTOR),
            "model_weight_updates": False,
        }, output_fn)
        return 0
    except Exception as exc:
        output_fn(f"Yuki learning reconciliation failed ({type(exc).__name__}).")
        return 4

def _run_operational_awareness_command(args, *, config_loader, output_fn) -> int:
    """Render a bounded local task snapshot; never starts workers or providers."""
    try:
        from automation.local_worker_runtime import LOCAL_OPERATOR_ACTOR
        from automation.task_runtime import TaskRuntime
        from automation.workflow_store import WorkflowRunStore
        from core.proactive_awareness import build_operational_awareness

        if type(args.limit) is not int or not 1 <= args.limit <= 100:
            raise ValueError("limit_must_be_between_1_and_100")
        if not isinstance(args.goal, str) or len(args.goal) > 2000:
            raise ValueError("goal_must_be_bounded_text")
        config = config_loader()
        workspace_value = config.get("workspace") if isinstance(config, dict) else None
        if not isinstance(workspace_value, (str, Path)) or not str(workspace_value).strip():
            raise ValueError("configured_workspace_required")
        workspace = Path(workspace_value).expanduser()
        workspace.mkdir(parents=True, exist_ok=True)
        runtime = TaskRuntime(
            WorkflowRunStore(str(workspace / "yuki_tasks.sqlite3")),
            authorize=lambda actor, action, _task: (
                actor == LOCAL_OPERATOR_ACTOR and action == "task:list"
            ),
        )
        tasks = runtime.list_task_summaries(
            actor_id=LOCAL_OPERATOR_ACTOR, limit=args.limit,
        )
        report = build_operational_awareness(
            current_goal=args.goal, tasks=tasks, workers=(),
        )
        _write_json({
            "snapshot": {
                "mode": report.snapshot.mode,
                "current_goal": report.snapshot.current_goal,
                "known_context": list(report.snapshot.known_context),
                "recent_events": list(report.snapshot.recent_events),
                "uncertainty": report.snapshot.uncertainty,
            },
            "attention_items": list(report.attention_items),
            "sources": {"authorized_task_summaries": len(tasks), "worker_registry_connected": False},
            "mutations_performed": False,
            "provider_initialized": False,
        }, output_fn)
        return 0
    except Exception as exc:
        output_fn(f"Yuki operational awareness failed ({type(exc).__name__}).")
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
        "Yuki persistent chat. /new, /list, /use ID, /history, /help, /quit. "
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
            output_fn("Commands: /new, /list, /use ID, /history, /quit.")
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


def run_cli(
    argv: Sequence[str] | None = None,
    *,
    config_loader: Callable = load_config,
    provider_factory: Callable = create_provider,
    readiness_builder: Callable = build_readiness_report,
    provider_readiness_builder: Callable = build_provider_readiness,
    conversation_runtime_factory: Callable = build_local_conversation_runtime,
    input_fn: Callable[[str], str] = input,
    output_fn: Callable[[str], object] = print,
    password_input: Callable[[str], str] | None = None,
) -> int:
    args = build_parser().parse_args(argv)

    if args.command == "release" and args.release_command == "gate":
        try:
            from core.production_release_gate import build_production_release_gate
            _write_json(build_production_release_gate(), output_fn)
            return 3
        except Exception as exc:
            output_fn(f"Yuki production release gate failed ({type(exc).__name__}).")
            return 4


    if args.command == "security" and args.security_command == "inference-keys":
        try:
            from core.oauth_os_key_provider import OSKeyringOAuthKeyProvider
            key_provider = OSKeyringOAuthKeyProvider(service_name="yuki")
            if args.key_command == "initialize":
                key_provider.initialize()
            active_key_id, _ = key_provider.current_key()
            _write_json({
                "status": "ready",
                "active_key_id": active_key_id,
                "historical_key_count": len(key_provider.key_ids()),
                "key_material_exposed": False,
            }, output_fn)
            return 0
        except Exception as exc:
            output_fn(f"Yuki inference key setup failed ({type(exc).__name__}).")
            return 3

    if args.command == "web":
        try:
            from api.launcher import main as run_web
            return int(run_web() or 0)
        except SystemExit as exc:
            if type(exc.code) is int:
                return exc.code
            if exc.code:
                output_fn(str(exc.code))
                return 2
            return 0
        except Exception as exc:
            output_fn(f"Yuki web server failed ({type(exc).__name__}).")
            return 1

    if args.command == "device-credentials":
        try:
            from core.device_credential_store import DeviceCredentialStore
            from core.local_owner_identity import load_or_create_local_owner_id
            config = config_loader()
            owner_id = load_or_create_local_owner_id(config.get("workspace"))
            credentials = DeviceCredentialStore(owner_id)
            if args.device_credentials_command == "store":
                read_secret = password_input or getpass
                token = read_secret("Yuki paired-device token (input hidden): ")
                if args.replace:
                    confirmation = input_fn("Replace the existing credential? Type REPLACE: ")
                    if confirmation.strip() != "REPLACE":
                        output_fn("Yuki: Device credential was not changed.")
                        return 1
                credentials.store_token(args.device_id, token, replace=args.replace)
                _write_json({
                    "stored": True, "device_id": args.device_id,
                    "credential_store": "native_os", "secret_exposed": False,
                }, output_fn)
                return 0
            if args.device_credentials_command == "remove":
                confirmation = input_fn("Delete this credential from the OS vault? Type DELETE: ")
                if confirmation.strip() != "DELETE":
                    output_fn("Yuki: Device credential was not deleted.")
                    return 1
                deleted = bool(credentials.delete_token(args.device_id, confirmed=True))
                _write_json({"deleted": deleted, "device_id": args.device_id}, output_fn)
                return 0
            return 2
        except Exception as exc:
            output_fn(f"Yuki device credential operation failed ({type(exc).__name__}).")
            return 3

    if args.command == "device-agent":
        import os
        from core.device_agent_client import DeviceAgentClient
        from core.device_credential_store import DeviceCredentialStore
        from core.local_owner_identity import load_or_create_local_owner_id
        endpoint = args.endpoint or os.environ.get("YUKI_DEVICE_ENDPOINT")
        sequence_file = args.sequence_file or os.environ.get("YUKI_DEVICE_SEQUENCE_FILE")
        if not endpoint or not args.device_id:
            output_fn(
                "Set YUKI_DEVICE_ENDPOINT and pass --device-id; import the token with "
                "yuki device-credentials store --device-id DEVICE_ID."
            )
            return 2
        try:
            config = config_loader()
            owner_id = load_or_create_local_owner_id(config.get("workspace"))
            token = DeviceCredentialStore(owner_id).get_token(args.device_id)
            client = DeviceAgentClient(
                endpoint, token,
                sequence_path=sequence_file or (Path.home() / ".yuki" / "device-sequence"),
            )
            client.run(interval_seconds=args.interval, once=args.once)
            return 0
        except KeyboardInterrupt:
            return 0
        except Exception as exc:
            output_fn(f"Yuki device agent failed ({type(exc).__name__}).")
            return 1

    if args.command == "awareness":
        return _run_operational_awareness_command(
            args, config_loader=config_loader, output_fn=output_fn,
        )

    if args.command == "intelligence" and args.intelligence_command == "status":
        try:
            from intelligence.status import build_intelligence_status
            _write_json(build_intelligence_status(config_loader()), output_fn)
            return 0
        except Exception as exc:
            output_fn(f"Yuki intelligence status failed ({type(exc).__name__}).")
            return 4

    if args.command == "intelligence" and args.intelligence_command == "benchmarks":
        try:
            from intelligence.benchmark_catalog import build_capability_benchmark_catalog
            _write_json(build_capability_benchmark_catalog(), output_fn)
            return 0
        except Exception as exc:
            output_fn(f"Yuki intelligence benchmark catalog failed ({type(exc).__name__}).")
            return 4

    if args.command == "agents" and args.agent_command == "readiness":
        try:
            from automation.capability_readiness import build_capability_readiness_report
            report = build_capability_readiness_report()
            _write_json({
                "total": report["total"],
                "counts": report["counts"],
                "executable_count": report["executable_count"],
                "evidence_source": "none_supplied",
                "entries": [
                    {
                        "capability_id": item.capability_id,
                        "catalog_status": item.catalog_status,
                        "readiness": item.readiness,
                        "executable": item.executable,
                        "reasons": list(item.reasons),
                    }
                    for item in report["entries"]
                ],
            }, output_fn)
            return 0
        except Exception as exc:
            output_fn(f"Yuki capability readiness failed ({type(exc).__name__}).")
            return 4

    if args.command == "agents" and args.agent_command == "spec" and args.agent_spec_command == "validate":
        try:
            from automation.agent_execution_spec import (
                AgentExecutionSpec,
                validate_execution_graph,
            )
            spec_path = Path(args.spec_file).expanduser()
            raw = spec_path.read_bytes()
            if len(raw) > 64 * 1024:
                raise ValueError("spec_file_too_large")
            def reject_duplicate_keys(pairs):
                parsed = {}
                for key, value in pairs:
                    if key in parsed:
                        raise ValueError("duplicate_json_object_key")
                    parsed[key] = value
                return parsed

            def reject_non_finite_constant(_value):
                raise ValueError("non_finite_json_number")

            document = json.loads(
                raw.decode("utf-8"),
                object_pairs_hook=reject_duplicate_keys,
                parse_constant=reject_non_finite_constant,
            )
            if not isinstance(document, list) or not 1 <= len(document) <= 64:
                raise ValueError("spec_file_must_contain_1_to_64_specs")
            specs = tuple(AgentExecutionSpec.from_dict(item) for item in document)
            order = validate_execution_graph(specs)
            _write_json({
                "status": "valid",
                "count": len(specs),
                "execution_order": list(order),
                "authorization_granted": False,
                "execution_started": False,
            }, output_fn)
            return 0
        except Exception as exc:
            output_fn(f"Yuki execution specification validation failed ({type(exc).__name__}).")
            return 4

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

    if args.command == "auth" and args.auth_command in {"login", "logout", "status"}:
        return _run_auth_session_command(
            args, input_fn=input_fn, output_fn=output_fn, password_input=password_input,
        )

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
            output_fn("Yuki owner account created. Sign in with this account in Yuki Desktop or the local web interface.")
            return 0
        except Exception as exc:
            output_fn(f"Yuki owner setup failed ({type(exc).__name__}).")
            return 2

    if args.command == "setup":
        return run_provider_setup(input_fn=input_fn, output_fn=output_fn)

    if args.command == "doctor":
        report = readiness_builder().to_dict()
        try:
            # This is configuration-only diagnostics: do not initialize a
            # provider, contact a network endpoint, or print credential values.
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

    if args.command == "skills" and args.skill_command == "packs":
        try:
            from core.skill_dependency_manager import plan_installed_skill_pack_dependencies
            plan = plan_installed_skill_pack_dependencies(args.skill_name)
            _write_json(plan.as_dict(), output_fn)
            return 0 if plan.ready else 3
        except Exception as exc:
            output_fn(f"Yuki skill dependency planning failed ({type(exc).__name__}).")
            return 4

    if args.command == "skills" and args.skill_command == "external":
        return _run_external_skill_command(args, config_loader=config_loader,
            input_fn=input_fn, output_fn=output_fn)

    if args.command == "memory":
        return _run_local_memory_command(
            args, config_loader=config_loader, input_fn=input_fn, output_fn=output_fn,
        )

    if args.command == "brain":
        from core.local_brain_application_runtime import build_local_brain_application_runtime
        runtime = None
        try:
            if args.brain_command == "tasks":
                if type(args.limit) is not int or not 1 <= args.limit <= 100:
                    raise ValueError("limit_must_be_between_1_and_100")
            config = config_loader()
            runtime = build_local_brain_application_runtime(config)
            if args.brain_command == "plan":
                if args.request_id is None:
                    plan = runtime.brain.create_plan(args.goal)
                else:
                    plan = runtime.brain.create_plan(
                        args.goal, idempotency_key=args.request_id,
                    )
                _write_json({
                    "plan_id": plan.plan_id,
                    "status": getattr(plan, "status", "created"),
                    "subtask_count": len(getattr(plan, "subtasks", ())),
                    "execution_started": False,
                    "approval_required_before_execution": True,
                }, output_fn)
                return 0
            if args.brain_command == "evolve":
                from automation.agent_coordinator import SubtaskSpec
                from automation.evolution_planner import EvolutionPlanner, EvolutionProposal

                request_id = args.request_id or uuid.uuid4().hex
                planner = EvolutionPlanner(runtime.workers.coordinator)
                proposal = EvolutionProposal(
                    objective=args.objective,
                    request_id=request_id,
                    subtasks=(SubtaskSpec(
                        subtask_id="evolution-review",
                        description=args.objective,
                        required_capabilities=("research",),
                        requires_approval=True,
                    ),),
                )
                planned = planner.plan(
                    actor_id=runtime.workers.operator_actor_id,
                    proposal=proposal,
                )
                _write_json({
                    "plan_id": planned.plan.plan_id,
                    "request_id": request_id,
                    "objective_digest": planned.objective_digest,
                    "approval_required": planned.approval_required,
                    "dispatch_started": planned.dispatch_started,
                    "execution_started": False,
                }, output_fn)
                return 0
            if args.brain_command == "status":
                plan = runtime.brain.get_plan(args.plan_id)
                _write_json({
                    "plan_id": plan.plan_id,
                    "status": getattr(plan, "status", "unknown"),
                    "subtask_count": len(getattr(plan, "subtasks", ())),
                    "execution_started": False,
                }, output_fn)
                return 0
            if args.brain_command == "tasks" and args.brain_task_command == "list":
                tasks = runtime.workers.runtime.list_task_summaries(
                    actor_id=runtime.workers.operator_actor_id,
                    limit=args.limit,
                )
                _write_json({
                    "tasks": tasks,
                    "count": len(tasks),
                    "execution_started": False,
                }, output_fn)
                return 0
            return 2
        except Exception as exc:
            output_fn(f"Yuki Brain operation failed ({type(exc).__name__}).")
            return 4
        finally:
            if runtime is not None:
                try:
                    runtime.close()
                except Exception:
                    output_fn("Yuki: Brain provider runtime could not close cleanly.")

    if args.command == "learning" and args.learning_command == "consent":
        return _run_learning_consent_command(args, config_loader=config_loader,
            input_fn=input_fn, output_fn=output_fn)

    if args.command == "learning" and args.learning_command == "reconcile":
        return _run_learning_reconciliation_command(args, config_loader=config_loader,
            output_fn=output_fn)

    if args.command == "learning" and args.learning_command == "proposals":
        return _run_learning_proposals_command(
            args, config_loader=config_loader, input_fn=input_fn,
            output_fn=output_fn,
        )

    if args.command == "chat":
        runtime = None
        try:
            config = config_loader()
            runtime = conversation_runtime_factory(config)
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

    try:
        config = config_loader()
        provider = provider_factory(config)
    except Exception as exc:
        output_fn(f"Yuki could not initialize the configured provider ({type(exc).__name__}).")
        return 2

    if args.command == "provider-test":
        try:
            if not provider.is_available():
                _write_json({
                    "provider": type(provider).__name__,
                    "status": "unavailable",
                    "verified": False,
                }, output_fn)
                return 3
            # This fixed, non-sensitive probe is sent only after the user
            # explicitly invokes provider-test. The model response is not
            # printed or persisted.
            answer = provider.generate("Reply with exactly: YUKI_CONNECTION_OK")
            if not isinstance(answer, str) or not answer.strip():
                raise RuntimeError("empty response")
        except Exception as exc:
            _write_json({
                "provider": type(provider).__name__,
                "status": "request_failed",
                "error_type": type(exc).__name__,
                "verified": False,
            }, output_fn)
            return 4
        _write_json({
            "provider": type(provider).__name__,
            "status": "connection_verified",
            "verified": True,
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
        _write_json({
            "provider": type(provider).__name__,
            "available": available,
            "availability_scope": availability_scope,
            "status": status,
        }, output_fn)
        # Exit zero only when the provider's own check establishes readiness.
        return 0 if status == "ready" else 3

    if args.command == "ask":
        answer, status = _safe_ask(provider, args.prompt)
        output_fn(answer)
        return status

    return 2


def main() -> int:
    try:
        return run_cli()
    except SystemExit as exc:
        return int(exc.code or 0)


if __name__ == "__main__":
    raise SystemExit(main())



def _run_local_memory_command(args, *, config_loader, input_fn, output_fn) -> int:
    """Run explicit local-memory actions; never save conversation text implicitly."""
    from types import SimpleNamespace
    from core.local_owner_identity import load_or_create_local_owner_id
    from core.local_cli_runtime import build_local_memory_service

    try:
        config = config_loader()
        owner_id = load_or_create_local_owner_id(config.get("workspace"))
        service = build_local_memory_service(config, owner_id)
        owner = SimpleNamespace(user_id=owner_id)
        if args.memory_command == "consent":
            action = args.memory_consent_command
            if action == "status":
                _write_json({"memory_context_consent": service.status(owner)["enabled"]}, output_fn)
                return 0
            if action == "enable":
                confirmation = input_fn(
                    "Enable retrieval of your encrypted local memory in CLI conversations? Type YES: "
                )
                if confirmation.strip() != "YES":
                    output_fn("Yuki: Memory consent was not changed.")
                    return 1
                _write_json({"memory_context_consent": service.set_enabled(owner, True)["enabled"]}, output_fn)
                return 0
            if action == "disable":
                _write_json({"memory_context_consent": service.set_enabled(owner, False)["enabled"]}, output_fn)
                return 0
        if args.memory_command == "remember":
            item = service.remember(owner, args.text, category=args.category)
            _write_json({"saved": True, "memory": item}, output_fn)
            return 0
        if args.memory_command == "list":
            if type(args.limit) is not int or not 1 <= args.limit <= 50:
                raise ValueError("memory_list_limit_must_be_between_1_and_50")
            _write_json({"memories": service.list(owner, limit=args.limit)}, output_fn)
            return 0
        if args.memory_command == "forget":
            deleted = service.forget(owner, args.memory_id)
            _write_json({"deleted": deleted}, output_fn)
            return 0
        return 2
    except Exception as exc:
        output_fn(f"Yuki memory operation failed ({type(exc).__name__}).")
        return 4
