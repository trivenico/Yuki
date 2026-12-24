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
    """Describe provider setup without network probes or secret-value disclosure."""
    if not isinstance(config, Mapping):
        raise TypeError("config_must_be_mapping")
    env = os.environ if environ is None else environ
    provider_value = config.get("provider", "openai")
    if not isinstance(provider_value, str):
        return {
            "provider": "unknown",
            "status": "invalid_configuration",
            "verified": False,
            "detail": "The selected provider configuration is invalid.",
        }
    provider = provider_value.strip().lower()
    if provider not in {"openai", "ollama", "gemini"}:
        return {
            "provider": provider or "unknown",
            "status": "invalid_configuration",
            "verified": False,
            "detail": "The selected provider is not supported by this readiness check.",
        }

    if provider == "openai":
        key_present = isinstance(env.get("OPENAI_API_KEY"), str) and bool(
            env.get("OPENAI_API_KEY", "").strip()
        )
        model_value = env.get("YUKI_OPENAI_MODEL", config.get("openai_model", ""))
        model = model_value.strip() if isinstance(model_value, str) else ""
        ready = key_present and bool(model)
        detail = (
            "API key is present and a model is selected; network access and inference are not verified."
            if ready else
            "Set OPENAI_API_KEY and select an OpenAI model. No key value is displayed."
        )
    elif provider == "ollama":
        executable = executable_finder("ollama")
        model_value = env.get("YUKI_OLLAMA_MODEL", config.get("ollama_model", ""))
        model = model_value.strip() if isinstance(model_value, str) else ""
        ready = bool(executable and model)
        detail = (
            "Ollama executable and model name are configured; server availability and inference are not verified."
            if ready else
            "Install Ollama and select a model. Server availability is not checked by doctor."
        )
    else:
        executable = executable_finder("gemini")
        ready = False
        detail = (
            "Gemini CLI is installed, but user authentication is not verified; strict readiness remains blocked."
            if executable else
            "Install the Gemini CLI and authenticate it for this user."
        )

    return {
        "provider": provider,
        "status": (
            "authentication_unverified" if provider == "gemini" and executable
            else "configured" if ready else "needs_setup"
        ),
        "verified": False,
        "detail": detail,
    }
