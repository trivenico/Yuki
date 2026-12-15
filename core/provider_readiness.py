"""Read-only provider setup diagnostics; never reveal secrets or send requests."""
from __future__ import annotations

import os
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
    if provider not in {"openai", "ollama", "unsloth", "gemini", "hybrid"}:
        return {
            "provider": provider or "unknown",
            "status": "invalid_configuration",
            "verified": False,
            "detail": "The selected provider is not supported.",
        }

    if provider == "openai":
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
    elif provider == "unsloth":
        model = str(env.get("YUKI_UNSLOTH_MODEL", config.get("unsloth_model", ""))).strip()
        key_present = bool(str(env.get("YUKI_LOCAL_OPENAI_API_KEY", "")).strip())
        endpoint = str(env.get("YUKI_UNSLOTH_BASE_URL", config.get(
            "unsloth_base_url", "http://127.0.0.1:30000/v1"
        ))).strip()
        ready = bool(model and key_present and endpoint)
        detail = (
            "Local model, loopback endpoint and authentication secret are configured; server availability and inference are not verified."
            if ready else
            "Configure a served model and loopback endpoint, and set YUKI_LOCAL_OPENAI_API_KEY in the secret manager."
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
