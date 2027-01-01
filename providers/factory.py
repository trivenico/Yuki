"""Construct the configured provider without implicit cloud fallback."""
from __future__ import annotations

import ipaddress
import os
from urllib.parse import urlsplit

from core.authorization import Principal
from core.resource_profile import build_resource_profile

from providers.gemini_cli import GeminiCLIProvider
from providers.hybrid import HybridProvider
from providers.mock import MockProvider
from providers.offline import OfflineProvider
from providers.ollama import OllamaProvider
from providers.llama_cpp import LlamaCppProvider
from providers.openai_compatible import OpenAICompatibleProvider


def _ollama_endpoint_is_loopback(value: str) -> bool:
    """Return true only when an Ollama endpoint is unambiguously host-local."""
    try:
        parsed = urlsplit(value)
        host = parsed.hostname
        if not host or parsed.username or parsed.password:
            return True
        normalized = host.rstrip(".").lower()
        if normalized == "localhost":
            return True
        try:
            return ipaddress.ip_address(normalized).is_loopback
        except ValueError:
            return False
    except (TypeError, ValueError):
        # Invalid endpoints are rejected by OllamaProvider; fail closed here too.
        return True


def create_provider(
    config=None, *, environ=None, cloud_authorization_gateway=None,
    cloud_principal=None, cloud_policy_revision=None,
    resource_profile_builder=build_resource_profile,
):
    """Build the configured real provider without implicit fallback.

    OpenAI is the default. Hybrid routing keeps inference local; task allow-lists
    are not authorization and cloud dispatch remains disabled until a trusted,
    execution-bound consent grant is enforced at the provider boundary. API keys
    are read from the process environment, never from YAML or committed files.
    The mock adapter remains available only to tests that call this factory explicitly.
    """
    cfg = dict(config or {})
    env = os.environ if environ is None else environ
    try:
        timeout = float(env.get("YUKI_PROVIDER_TIMEOUT_SECONDS", cfg.get("provider_timeout_seconds", 45)))
    except (TypeError, ValueError) as exc:
        raise ValueError("YUKI_PROVIDER_TIMEOUT_SECONDS must be a number from 1 to 120.") from exc
    if isinstance(env.get("YUKI_PROVIDER_TIMEOUT_SECONDS", cfg.get("provider_timeout_seconds", 45)), bool) or not 1 <= timeout <= 120:
        raise ValueError("Provider Timeout must be between 1 and 120 seconds.")
    selected = str(cfg.get("provider", "openai")).strip().lower()
    # Reject unsupported provider names before constructing any adapter. In
    # particular, an invalid selection must not instantiate Ollama (which may
    # fail first because its model is unset and obscure the actual config error).
    if selected not in {"mock", "offline", "openai", "gemini", "ollama", "hybrid", "llama_cpp"}:
        raise ValueError("provider must be one of: openai, ollama, gemini, hybrid, llama_cpp (mock is test-only).")
    ollama_base_url = str(cfg.get("ollama_base_url", "http://127.0.0.1:11434"))
    requires_host_model = (
        selected in {"hybrid", "llama_cpp"}
        or (selected == "ollama" and _ollama_endpoint_is_loopback(ollama_base_url))
    )
    if selected == "llama_cpp" or (requires_host_model and _ollama_endpoint_is_loopback(ollama_base_url)):
        profile = resource_profile_builder()
        if not profile.model_loading_allowed:
            raise ValueError(
                f"Local model provider '{selected}' is disabled by the "
                f"'{profile.name}' resource profile; select the offline provider "
                "or configure an explicitly remote inference endpoint."
            )
    cloud_auth = (cloud_authorization_gateway, cloud_principal, cloud_policy_revision)
    if any(value is not None for value in cloud_auth) and not all(value is not None for value in cloud_auth):
        raise TypeError("cloud authorization requires gateway, principal and policy revision together.")
    if cloud_principal is not None and not isinstance(cloud_principal, Principal):
        raise TypeError("cloud_principal must be an authenticated Principal.")
    if any(value is not None for value in cloud_auth) and selected != "hybrid":
        raise ValueError("cloud authorization dependencies are only valid for the hybrid provider.")
    if selected == "mock":
        return MockProvider()
    if selected == "offline":
        return OfflineProvider()
    if selected == "openai":
        model = str(env.get("YUKI_OPENAI_MODEL", cfg.get("openai_model", "gpt-4.1-mini"))).strip()
        return OpenAICompatibleProvider(
            model,
            api_key_env="OPENAI_API_KEY",
            base_url=str(env.get("YUKI_OPENAI_BASE_URL", "https://api.openai.com/v1")),
            timeout=timeout,
            environ=env,
        )
    if selected == "llama_cpp":
        model = str(env.get("YUKI_LLAMA_CPP_MODEL", cfg.get("llama_cpp_model", ""))).strip()
        endpoint = str(env.get("YUKI_LLAMA_CPP_BASE_URL", cfg.get("llama_cpp_base_url", "http://127.0.0.1:8080/v1"))).strip()
        return LlamaCppProvider(model, base_url=endpoint, timeout=timeout)
    if selected == "gemini":
        return GeminiCLIProvider(
            timeout=timeout,
            max_prompt_chars=cfg.get("gemini_max_prompt_chars", 20000),
            max_output_chars=cfg.get("gemini_max_output_chars", 50000),
        )
    local = OllamaProvider(
        base_url=ollama_base_url,
        model=str(cfg.get("ollama_model", env.get("YUKI_OLLAMA_MODEL", ""))),
        timeout=timeout,
    )
    if selected == "ollama":
        return local
    cloud_model = str(env.get("YUKI_CLOUD_MODEL", "")).strip()
    cloud = None
    if cloud_model:
        cloud = OpenAICompatibleProvider(
            cloud_model,
            api_key_env=str(env.get("YUKI_CLOUD_API_KEY_ENV", "OPENAI_API_KEY")),
            base_url=str(env.get("YUKI_CLOUD_BASE_URL", "https://api.openai.com/v1")),
            timeout=timeout,
            environ=env,
        )
    raw_tasks = str(env.get("YUKI_CLOUD_TASKS", "")).strip()
    cloud_tasks = [item.strip() for item in raw_tasks.split(",") if item.strip()]
    return HybridProvider(
        local, cloud, cloud_tasks=cloud_tasks,
        cloud_authorization_gateway=cloud_authorization_gateway,
        cloud_principal=cloud_principal,
        cloud_policy_revision=cloud_policy_revision,
        owns_providers=True,
    )
