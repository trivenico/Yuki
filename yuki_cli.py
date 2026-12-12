"""Thin CLI entry point for Yuki's provider, diagnostics and persistent chat."""
from __future__ import annotations

import argparse
import json
import os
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
from providers.factory import create_provider
from providers.semantic_verifier import IndependentSemanticVerifier
from core.provider_setup import run_provider_setup
from core.terminal_output import sanitize_terminal_text


def _verification_summary(value) -> str:
    if not isinstance(value, dict):
        return "Verification provenance unavailable; no verification claim is made."
    citation = value.get("citation_integrity", "not_run")
    verifier = value.get("independent_verifier", "not_run")
    entailment = value.get("semantic_entailment", "not_proven")
    reason = value.get("reason", "unknown")
    return sanitize_terminal_text(
        "Verification provenance: citation_integrity=" + str(citation)
        + "; independent_verifier=" + str(verifier)
        + "; semantic_entailment=" + str(entailment)
        + "; reason=" + str(reason)
    )

def _build_cli_conversation_runtime(config, *, provider_factory=create_provider):
    """Compose persistent CLI chat with the same optional independent verifier policy."""
    answer_provider = provider_factory(config)
    verifier_provider = None
    verifier = None
    env = dict(os.environ)
    provider_name = env.get("YUKI_VERIFIER_PROVIDER", "").strip().lower()
    verifier_model = env.get("YUKI_VERIFIER_MODEL", "").strip()
    try:
        if provider_name or verifier_model:
            if not provider_name or not verifier_model:
                raise ValueError("both YUKI_VERIFIER_PROVIDER and YUKI_VERIFIER_MODEL are required")
            if provider_name not in {"openai", "ollama"}:
                raise ValueError("YUKI_VERIFIER_PROVIDER must be openai or ollama")
            verifier_env = dict(env)
            verifier_env["YUKI_OPENAI_MODEL"] = verifier_model
            verifier_env["YUKI_OLLAMA_MODEL"] = verifier_model
            verifier_config = dict(config)
            verifier_config["provider"] = provider_name
            base_url = env.get("YUKI_VERIFIER_BASE_URL", "").strip()
            if base_url:
                if provider_name == "openai":
                    verifier_env["YUKI_OPENAI_BASE_URL"] = base_url
                else:
                    verifier_config["ollama_base_url"] = base_url
            verifier_provider = provider_factory(verifier_config, environ=verifier_env)
            verifier = IndependentSemanticVerifier(
                verifier_provider, answer_provider=answer_provider,
            )
        runtime = build_local_conversation_runtime(
            config,
            provider_factory=lambda _config: answer_provider,
            semantic_verifier=verifier,
        )
        runtime._cli_answer_provider = answer_provider
        return runtime
    except Exception:
        for resource in (verifier if verifier is not None else verifier_provider, answer_provider):
            close = getattr(resource, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass
        raise


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="yuki", description="Yuki AI assistant")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("doctor", help="Report local runtime and Ollama readiness")
    sub.add_parser("setup", help="Choose a provider and save non-secret preferences")
    sub.add_parser("provider-status", help="Check the configured provider")
    sub.add_parser("provider-test", help="Send a minimal live request to verify provider connectivity")

    ask = sub.add_parser("ask", help="Deprecated: use persistent Brain chat instead")
    ask.add_argument("prompt", help="Prompt text")

    sub.add_parser("chat", help="Start persistent local conversation chat")

    auth = sub.add_parser("auth", help="Manage the local Yuki owner account")
    auth_commands = auth.add_subparsers(dest="auth_command", required=True)
    auth_commands.add_parser("bootstrap-admin", help="Create the first local administrator account")
    return parser


def _write_json(value, output_fn: Callable[[str], object] = print) -> None:
    output_fn(json.dumps(value, indent=2, ensure_ascii=False, sort_keys=True))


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
                output_fn(f"{speaker}> " + sanitize_terminal_text(item["content"]))
                if item["role"] == "assistant":
                    output_fn("Yuki: " + _verification_summary(item.get("verification")))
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
            output_fn("Yuki> " + sanitize_terminal_text(result["answer"]))
            output_fn("Yuki: " + _verification_summary(result.get("verification")))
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
    conversation_runtime_factory: Callable | None = None,
    input_fn: Callable[[str], str] = input,
    output_fn: Callable[[str], object] = print,
    password_input: Callable[[str], str] | None = None,
) -> int:
    args = build_parser().parse_args(argv)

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

    if args.command == "doctor":
        report = readiness_builder().to_dict()
        _write_json(report, output_fn)
        return 0

    if args.command == "chat":
        runtime = None
        try:
            config = config_loader()
            runtime = (
                conversation_runtime_factory(config)
                if conversation_runtime_factory is not None
                else _build_cli_conversation_runtime(config, provider_factory=provider_factory)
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
                finally:
                    provider = getattr(runtime, "_cli_answer_provider", None)
                    close_provider = getattr(provider, "close", None)
                    if callable(close_provider):
                        try:
                            close_provider()
                        except Exception:
                            output_fn("Yuki: Provider resources could not close cleanly.")

    if args.command == "ask":
        output_fn(
            "Yuki: The direct provider shortcut is disabled because it bypasses "
            "conversation grounding and verification. Use 'yuki chat' instead."
        )
        return 5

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

    return 2


def main() -> int:
    try:
        return run_cli()
    except SystemExit as exc:
        return int(exc.code or 0)


if __name__ == "__main__":
    raise SystemExit(main())
