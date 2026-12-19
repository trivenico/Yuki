"""Read-only provider setup diagnostics; never reveal secrets or send requests."""
from __future__ import annotations

import ipaddress
import os
from urllib.parse import urlsplit
import shutil
from collections.abc import Callable, Mapping
from typing import Any


def build_provider_readiness(
    config: Mapping[str, Any],
    *,
    environ: Mapping[str, str] | None = None,
    executable_finder: Callable[[str], str | None] = shutil.which,
) -> dict[str, Any]:
    """Describe provider configuration without probing networks or reading secret values."""
    if not isinstance(config, Mapping):
        raise TypeError("config must be a mapping")
    env = os.environ if environ is None else environ
    provider = str(config.get("provider", "openai")).strip().lower()
    if provider not in {"offline", "openai", "ollama", "unsloth", "llama_cpp", "gemini", "hybrid"}:
        return {
            "provider": provider or "unknown",
            "status": "invalid_configuration",
            "verified": False,
            "detail": "The selected provider is not supported.",
        }

    if provider == "offline":
        ready = True
        detail = "Deterministic model-free mode is available; it does not provide generative AI reasoning or network inference."
    elif provider == "openai":
        key_present = bool(str(env.get("OPENAI_API_KEY", "")).strip())
        model = str(env.get("YUKI_OPENAI_MODEL", config.get("openai_model", ""))).strip()
        ready = key_present and bool(model)
        detail = (
            "API key is present and a model is selected; network access and inference are not verified."
            if ready else
            "Set OPENAI_API_KEY and select an OpenAI model. No key value is read or displayed."
        )
    elif provider == "ollama":
        executable = executable_finder("ollama")
        model = str(env.get("YUKI_OLLAMA_MODEL", config.get("ollama_model", ""))).strip()
        ready = bool(executable and model)
        detail = (
            "Ollama executable and model name are configured; server availability and inference are not verified."
            if ready else
            "Install Ollama and select an installed model. Server availability is not checked by doctor."
        )
    elif provider == "llama_cpp":
        model = str(env.get("YUKI_LLAMACPP_MODEL", config.get("llama_cpp_model", ""))).strip()
        endpoint = str(env.get("YUKI_LLAMACPP_BASE_URL", config.get(
            "llama_cpp_base_url", "http://127.0.0.1:8080/v1"
        ))).strip().rstrip("/")
        endpoint_valid = False
        try:
            parsed = urlsplit(endpoint)
            host = (parsed.hostname or "").rstrip(".").lower()
            port = parsed.port
            address = ipaddress.ip_address(host)
            endpoint_valid = (
                parsed.scheme.lower() == "http" and address.is_loopback
                and (port is None or port > 0)
                and not parsed.username and not parsed.password
                and not parsed.query and not parsed.fragment
                and parsed.path in ("", "/", "/v1") and len(endpoint) <= 2048
            )
        except ValueError:
            endpoint_valid = False
        ready = bool(model and len(model) <= 120 and endpoint_valid)
        detail = (
            "llama.cpp model and literal loopback endpoint are configured; server availability and inference are not verified."
            if ready else
            "Configure YUKI_LLAMACPP_MODEL and a plain-HTTP literal loopback YUKI_LLAMACPP_BASE_URL. No remote endpoint is permitted."
        )
    elif provider == "unsloth":
        model = str(env.get("YUKI_UNSLOTH_MODEL", config.get("unsloth_model", ""))).strip()
        key_present = bool(str(env.get("YUKI_LOCAL_OPENAI_API_KEY", "")).strip())
        endpoint = str(env.get("YUKI_UNSLOTH_BASE_URL", config.get(
            "unsloth_base_url", "http://127.0.0.1:30000/v1"
        ))).strip().rstrip("/")
        endpoint_valid = False
        try:
            parsed = urlsplit(endpoint)
            host = (parsed.hostname or "").rstrip(".").lower()
            parsed.port
            address = ipaddress.ip_address(host)
            endpoint_valid = (
                parsed.scheme.lower() in {"http", "https"}
                and address.is_loopback
                and not parsed.username and not parsed.password
                and not parsed.query and not parsed.fragment
                and len(endpoint) <= 2048
            )
        except ValueError:
            endpoint_valid = False
        ready = bool(model and len(model) <= 120 and key_present and endpoint_valid)
        detail = (
            "Local model, literal loopback endpoint and authentication secret are configured; server availability and inference are not verified."
            if ready else
            "Configure a served model, a literal loopback IP endpoint, and YUKI_LOCAL_OPENAI_API_KEY in the secret manager."
        )
    elif provider == "gemini":
        executable = executable_finder("gemini")
        ready = bool(executable)
        detail = (
            "Gemini CLI is installed; user authentication and inference are not verified."
            if ready else
            "Install the Gemini CLI and authenticate it for this user."
        )
    else:
        executable = executable_finder("ollama")
        model = str(env.get("YUKI_OLLAMA_MODEL", config.get("ollama_model", ""))).strip()
        raw_tasks = str(env.get("YUKI_CLOUD_TASKS", "")).strip()
        cloud_model = str(env.get("YUKI_CLOUD_MODEL", "")).strip()
        cloud_key_env = str(env.get("YUKI_CLOUD_API_KEY_ENV", "OPENAI_API_KEY")).strip()
        cloud_key_present = bool(str(env.get(cloud_key_env, "")).strip()) if cloud_key_env.isidentifier() else False
        ready = bool(executable and model)
        cloud_ready = bool(raw_tasks and cloud_model and cloud_key_present)
        detail = (
            "Local Ollama route is configured; explicitly allow-listed cloud tasks "
            + ("also have credentials configured." if cloud_ready else "are not fully configured.")
            + " No network or inference checks were made."
        ) if ready else (
            "Configure Ollama and a local model. Cloud routing remains separately allow-listed."
        )

    return {
        "provider": provider,
        "status": "configured" if ready else "needs_setup",
        "verified": False,
        "detail": detail,
    }
