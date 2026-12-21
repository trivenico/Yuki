"""Thin CLI entry point for Yuki's provider, diagnostics and persistent chat."""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
from dataclasses import asdict
import uuid
from getpass import getpass
from pathlib import Path
from collections.abc import Callable, Sequence

from core.config import load_config
from core.local_cli_runtime import build_local_conversation_runtime
from core.portable_paths import desktop_data_root, ensure_private_directory, workspace_path
from core.sqlite_file_security import prepare_private_sqlite_path
from core.auth import BuiltInAuthService
from ui.desktop.storage import prepare_private_desktop_root
from core.readiness import build_readiness_report
from providers.factory import create_provider
from core.provider_application_runtime import build_provider_application_runtime
from core.provider_setup import run_provider_setup
from core.provider_readiness import build_provider_readiness
from core.local_brain_application_runtime import build_local_brain_application_runtime
from core.yuki_application_runtime import build_yuki_application_runtime
from knowledge.sqlite_repository import initialize_knowledge_schema, KNOWLEDGE_SCHEMA_VERSION


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="yuki", description="Yuki AI assistant")
    sub = parser.add_subparsers(dest="command", required=True)

    doctor = sub.add_parser("doctor", help="Report local runtime and selected-provider setup readiness")
    doctor.add_argument("--strict", action="store_true", help="Return non-zero when the selected provider is not configured")
    sub.add_parser("setup", help="Choose deterministic offline mode, OpenAI, Ollama, Unsloth-compatible local inference, loopback llama.cpp, Gemini CLI, or explicit Hybrid routing")
    sub.add_parser("provider-status", help="Check the configured provider")
    sub.add_parser("provider-test", help="Verify a live provider request or report deterministic offline availability")

    ask = sub.add_parser("ask", help="Send one prompt to the configured provider")
    ask.add_argument("prompt", help="Prompt text")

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

    knowledge = sub.add_parser("knowledge", help="Manage the local Knowledge Core database")
    knowledge_commands = knowledge.add_subparsers(dest="knowledge_command", required=True)
    knowledge_commands.add_parser("status", help="Inspect local Knowledge Core schema readiness")
    knowledge_commands.add_parser("init", help="Initialize or safely migrate the local Knowledge Core schema")
    knowledge_commands.add_parser("verify", help="Run read-only SQLite integrity and foreign-key checks")

    capabilities = sub.add_parser("capabilities", help="Inspect registered capability contracts")
    capability_commands = capabilities.add_subparsers(dest="capability_command", required=True)
    capability_commands.add_parser("list", help="List capability manifest entries and evidence status")

    intelligence = sub.add_parser("intelligence", help="Inspect measurable intelligence evaluation foundations")
    intelligence_commands = intelligence.add_subparsers(dest="intelligence_command", required=True)
    intelligence_commands.add_parser("status", help="Show read-only provider, resource and intelligence foundation status")
    intelligence_commands.add_parser("benchmarks", help="Show unscored capability dimensions and evidence requirements")

    skills = sub.add_parser("skills", help="Inspect local skill candidates safely")
    skill_commands = skills.add_subparsers(dest="skill_command", required=True)
    skill_commands.add_parser("scan", help="Statically scan skills without importing or executing them")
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
    external_install = external_commands.add_parser(
        "install", help="Acquire and install one pinned GitHub skill after explicit local approval"
    )
    external_update = external_commands.add_parser(
        "update", help="Install a newer pinned version alongside retained prior versions"
    )
    for version_command in (external_install, external_update):
        version_command.add_argument("--repository", required=True)
        version_command.add_argument("--commit", required=True, help="Immutable 40- or 64-character Git commit SHA")
        version_command.add_argument("--skill-path", required=True, help="Explicit repository-relative skill directory")
    external_commands.add_parser("installed-list", aliases=["list-installed"], help="List verified installed skill versions for this local owner")
    external_show_installed = external_commands.add_parser("installed-show", aliases=["inspect"], help="Inspect one installed skill and verify its resource hashes")
    external_show_installed.add_argument("install_id")
    external_uninstall = external_commands.add_parser("uninstall", aliases=["remove"], help="Remove one exact owner-owned installed skill version")
    external_uninstall.add_argument("install_id")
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
        workspace = workspace_path(str(workspace_value))
        ensure_private_directory(workspace)
        actor = load_or_create_local_owner_id(workspace)
        catalog = ExternalSkillCatalog(workspace / "external_skill_catalog")

        if args.external_command in {"installed-list", "list-installed", "installed-show", "inspect", "uninstall", "remove"}:
            from core.installed_skill_registry import (
                get_installed_skill, list_installed_skills, uninstall_skill,
            )
            installed_root = workspace / "external_skills" / "installed"
            if args.external_command in {"installed-list", "list-installed"}:
                records = list_installed_skills(installed_root, owner_id=actor)
                _write_json({
                    "execution_enabled": False,
                    "count": len(records),
                    "installed": [
                        {
                            "install_id": item.install_id,
                            "repository": item.repository,
                            "commit": item.commit,
                            "skill_path": item.skill_path,
                            "tree_digest": item.tree_digest,
                            "installed_at": item.installed_at,
                            "resource_count": item.resource_count,
                            "total_bytes": item.total_bytes,
                            "trust_state": "installed_untrusted",
                        }
                        for item in records
                    ],
                }, output_fn)
                return 0
            if args.external_command in {"installed-show", "inspect"}:
                item = get_installed_skill(
                    installed_root, owner_id=actor, install_id=args.install_id,
                )
                _write_json({
                    "install_id": item.install_id,
                    "directory": str(item.directory),
                    "repository": item.repository,
                    "commit": item.commit,
                    "skill_path": item.skill_path,
                    "tree_digest": item.tree_digest,
                    "installed_at": item.installed_at,
                    "resource_count": item.resource_count,
                    "total_bytes": item.total_bytes,
                    "trust_state": "installed_untrusted",
                    "execution_enabled": False,
                }, output_fn)
                return 0
            confirmation = input_fn(
                f"Remove this exact installed skill version {args.install_id}? [y/N] "
            )
            if not isinstance(confirmation, str) or confirmation.strip().lower() not in {"y", "yes"}:
                output_fn("Yuki: Installed skill removal cancelled.")
                return 2
            removed = uninstall_skill(
                installed_root, owner_id=actor,
                install_id=args.install_id, confirmed=True,
            )
            _write_json({
                "install_id": removed.install_id,
                "removed": True,
                "repository": removed.repository,
                "commit": removed.commit,
                "skill_path": removed.skill_path,
                "tree_digest": removed.tree_digest,
                "execution_enabled": False,
            }, output_fn)
            return 0

        if args.external_command in {"install", "update"}:
            from core.github_https_transport import GitHubHTTPSJSONTransport
            from core.github_skill_source import (
                GitHubSkillAcquisitionError, GitHubSkillSource,
            )
            from core.skill_install_approval import LocalSkillInstallApprovalStore
            from core.skill_packs import read_skill_pack_bytes
            from core.verified_skill_installer import install_verified_skill, verified_skill_tree_digest

            from core.installed_skill_registry import list_installed_skills

            installed_root = workspace / "external_skills" / "installed"
            prior_versions = list_installed_skills(installed_root, owner_id=actor)
            matching_versions = tuple(
                item for item in prior_versions
                if item.repository == args.repository and item.skill_path == args.skill_path
            )
            if args.external_command == "update":
                if not matching_versions:
                    output_fn("Yuki: No verified installed version matches this repository and skill path; use install first.")
                    return 2
                if any(item.commit == args.commit for item in matching_versions):
                    output_fn("Yuki: This exact commit is already installed; no update is needed.")
                    return 2

            token = os.environ.get("GITHUB_TOKEN")
            transport = GitHubHTTPSJSONTransport(token=token if token else None)
            source = GitHubSkillSource(request_json=transport)
            try:
                preview, verified = source.acquire(
                    args.repository, args.commit, args.skill_path,
                )
            except GitHubSkillAcquisitionError as exc:
                compatibility_preview = exc.preview
                if compatibility_preview is None:
                    raise
                _write_json({
                    **compatibility_preview.to_dict(),
                    "compatibility_status": "incomplete",
                    "reason": str(exc),
                    "trust_state": "not_installed",
                }, output_fn)
                output_fn(
                    "Yuki: This pinned skill contains unsupported resources; "
                    "review the compatibility report. Nothing was installed."
                )
                return 2
            manifest = next(item for item in verified.resources if item.path == "SKILL.md")
            metadata = read_skill_pack_bytes(manifest.content, ".md")
            output_fn("Pinned external skill preview (untrusted; scripts and dependencies are never executed):")
            _write_json({
                "repository": preview.repository,
                "commit": preview.commit,
                "skill_path": preview.skill_path,
                "name": metadata["name"],
                "description": metadata["description"],
                "license": metadata.get("license", "unspecified"),
                "resources": [{"path": item.path, "size": item.size} for item in preview.resources],
                "total_bytes": preview.total_bytes,
                "execution_enabled": False,
            }, output_fn)
            if args.external_command == "update":
                _write_json({
                    "update_mode": "versioned",
                    "previous_versions_retained": [
                        {"commit": item.commit, "install_id": item.install_id}
                        for item in matching_versions
                    ],
                    "rollback_note": "Previous immutable versions remain on disk; automatic activation rollback is not implemented.",
                }, output_fn)
                prompt = "Install this newer pinned version and retain every previous version? [y/N] "
            else:
                prompt = "Install this exact pinned skill as untrusted data-only content? [y/N] "
            confirmation = input_fn(prompt)
            if not isinstance(confirmation, str) or confirmation.strip().lower() not in {"y", "yes"}:
                output_fn("Yuki: External skill operation cancelled; no files were installed.")
                return 2

            approval_store = LocalSkillInstallApprovalStore(
                workspace / "skill-install-approvals.sqlite3",
            )
            approval_token = approval_store.issue(
                owner_id=actor,
                repository=preview.repository,
                commit=preview.commit,
                skill_path=preview.skill_path,
                tree_digest=verified_skill_tree_digest(verified),
                confirmed=True,
                ttl_seconds=120,
            )

            def verify_local_owner_approval(**binding):
                return approval_store.consume(token=approval_token, **binding)

            installed = install_verified_skill(
                verified,
                owner_id=actor,
                confirm=True,
                verify_owner_approval=verify_local_owner_approval,
                directory=installed_root,
            )
            _write_json({
                "operation": args.external_command,
                "previous_versions_retained": [
                    item.install_id for item in matching_versions
                ] if args.external_command == "update" else [],
                "install_id": installed.install_id,
                "directory": str(installed.directory),
                "repository": preview.repository,
                "commit": preview.commit,
                "skill_path": preview.skill_path,
                "tree_digest": installed.tree_digest,
                "resource_count": installed.resource_count,
                "total_bytes": installed.total_bytes,
                "trust_state": "installed_untrusted",
                "execution_enabled": False,
            }, output_fn)
            return 0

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
            record = catalog.get(args.skill_id)
            # Instructions are displayed as untrusted data, never interpreted.
            _write_json(record, output_fn)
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

    if args.command == "intelligence" and args.intelligence_command == "status":
        try:
            from intelligence.status import build_intelligence_status
            config = config_loader()
            _write_json(build_intelligence_status(config), output_fn)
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
            workspace = workspace_path(str(workspace_value))
            ensure_private_directory(workspace)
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

    if args.command == "knowledge":
        database_path = desktop_data_root() / "knowledge" / "knowledge.sqlite3"
        if args.knowledge_command == "status":
            if database_path.parent.is_symlink() or database_path.is_symlink():
                output_fn("Yuki Knowledge Core status refused an unsafe symlink path.")
                return 4
            if not database_path.is_file():
                _write_json({
                    "status": "not_initialized",
                    "schema_version": None,
                    "required_schema_version": KNOWLEDGE_SCHEMA_VERSION,
                    "database": str(database_path),
                    "search_enabled": False,
                }, output_fn)
                return 0
            connection = None
            try:
                connection = sqlite3.connect(
                    database_path.resolve().as_uri() + "?mode=ro", uri=True,
                    timeout=5.0,
                )
                version = connection.execute("PRAGMA user_version").fetchone()[0]
                compatible = version == KNOWLEDGE_SCHEMA_VERSION
                _write_json({
                    "status": "schema_ready" if compatible else "migration_required",
                    "schema_version": version,
                    "required_schema_version": KNOWLEDGE_SCHEMA_VERSION,
                    "database": str(database_path),
                    "search_enabled": False,
                    "note": "Search remains disabled until host authentication, workspace grants, source verification and parser trust are composed.",
                }, output_fn)
                return 0 if compatible else 3
            except (sqlite3.Error, OSError) as exc:
                output_fn(f"Yuki Knowledge Core status failed ({type(exc).__name__}).")
                return 4
            finally:
                if connection is not None:
                    connection.close()
        if args.knowledge_command == "verify":
            if database_path.parent.is_symlink() or database_path.is_symlink():
                output_fn("Yuki Knowledge Core verification refused an unsafe symlink path.")
                return 4
            if not database_path.is_file():
                _write_json({
                    "status": "not_initialized",
                    "schema_version": None,
                    "required_schema_version": KNOWLEDGE_SCHEMA_VERSION,
                    "integrity_check": "not_run",
                    "foreign_key_violations": None,
                    "database": str(database_path),
                }, output_fn)
                return 3
            connection = None
            try:
                connection = sqlite3.connect(
                    database_path.resolve().as_uri() + "?mode=ro",
                    uri=True,
                    timeout=5.0,
                )
                version = connection.execute("PRAGMA user_version").fetchone()[0]
                integrity_rows = connection.execute("PRAGMA integrity_check").fetchall()
                integrity_messages = [str(row[0]) for row in integrity_rows[:20]]
                integrity_ok = integrity_messages == ["ok"]
                foreign_key_rows = connection.execute("PRAGMA foreign_key_check").fetchall()
                foreign_key_count = len(foreign_key_rows)
                schema_ok = version == KNOWLEDGE_SCHEMA_VERSION
                passed = schema_ok and integrity_ok and foreign_key_count == 0
                _write_json({
                    "status": "verified" if passed else "needs_attention",
                    "schema_version": version,
                    "required_schema_version": KNOWLEDGE_SCHEMA_VERSION,
                    "integrity_check": "ok" if integrity_ok else integrity_messages,
                    "foreign_key_violations": foreign_key_count,
                    "database": str(database_path),
                    "search_enabled": False,
                }, output_fn)
                return 0 if passed else 3
            except (sqlite3.Error, OSError, ValueError) as exc:
                output_fn(f"Yuki Knowledge Core verification failed ({type(exc).__name__}).")
                return 4
            finally:
                if connection is not None:
                    connection.close()
        connection = None
        try:
            private_root = prepare_private_desktop_root(desktop_data_root())
            ensure_private_directory(private_root / "knowledge")
            secured_database_path = prepare_private_sqlite_path(database_path)
            connection = sqlite3.connect(secured_database_path, timeout=5.0)
            version = initialize_knowledge_schema(connection)
            connection.close()
            connection = None
            _write_json({
                "status": "schema_ready",
                "schema_version": version,
                "required_schema_version": KNOWLEDGE_SCHEMA_VERSION,
                "database": str(database_path),
                "search_enabled": False,
            }, output_fn)
            return 0
        except Exception as exc:
            output_fn(f"Yuki Knowledge Core initialization failed ({type(exc).__name__}).")
            return 4
        finally:
            if connection is not None:
                connection.close()

    if args.command == "capabilities":
        try:
            from core.capabilities import capability_readiness
            _write_json(capability_readiness(repository_root=Path(__file__).resolve().parent), output_fn)
            return 0
        except Exception as exc:
            output_fn(f"Yuki capability inventory failed ({type(exc).__name__}).")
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
            workspace = workspace_path(str(config.get("workspace", ".")))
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
        if args.command == "provider-test":
            try:
                if not provider.is_available():
                    _write_json({
                        "provider": type(provider).__name__,
                        "status": "unavailable",
                        "verified": False,
                    }, output_fn)
                    return 3
                availability_scope = getattr(provider, "availability_scope", "provider_defined")
                if availability_scope == "local_deterministic":
                    _write_json({
                        "provider": type(provider).__name__,
                        "status": "offline_mode_available",
                        "verified": False,
                        "detail": "Deterministic offline mode is available; no model inference or remote connection was tested.",
                    }, output_fn)
                    return 0
                # Explicit, fixed probe; never display or persist model output.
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
            elif availability_scope == "local_deterministic":
                status = "offline_mode_available"
            else:
                status = "ready"
            _write_json({
                "provider": type(provider).__name__,
                "available": available,
                "availability_scope": availability_scope,
                "status": status,
            }, output_fn)
            return 0 if status in {"ready", "offline_mode_available"} else 3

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
