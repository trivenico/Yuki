"""Construct the configured provider without implicit cloud fallback."""
from __future__ import annotations

import ipaddress
import os
from urllib.parse import urlsplit

from providers.gemini_cli import GeminiCLIProvider
from providers.hybrid import HybridProvider
from providers.mock import MockProvider
from providers.ollama import OllamaProvider
from providers.local_openai_compatible import LocalOpenAICompatibleProvider
from providers.openai_compatible import OpenAICompatibleProvider
from providers.offline import OfflineProvider
from providers.llama_cpp import LlamaCppProvider
from core.resource_profile import build_resource_profile


def _ollama_endpoint_is_loopback(value: str) -> bool:
    """Identify host-local Ollama endpoints without resolving DNS names."""
    try:
        parsed = urlsplit(value)
        host = (parsed.hostname or "").rstrip(".").lower()
        parsed.port
        if not host or parsed.username or parsed.password:
            return True
        if host == "localhost":
            return True
    except ValueError:
        return True  # The provider's strict URL validator will reject malformed URLs.
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False  # A non-loopback DNS host is an explicitly remote endpoint.


def create_provider(
    config=None, *, environ=None, resource_profile_builder=build_resource_profile,
    cloud_authorization_gateway=None, cloud_principal=None, cloud_policy_revision=None,
):
    """Build the configured real provider without implicit fallback.

    OpenAI is the default. Hybrid routing remains local unless a public-data
    task is allow-listed, has explicit per-request consent, and passes the
    trusted host AuthorizationGateway decision bound to the principal,
    consent reference, policy revision, prompt digest and provider destination.
    An allowlist is not authorization. API keys are read from the process
    environment, never from YAML or committed files. The mock adapter remains
    available only to tests that call this factory explicitly.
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
    cloud_auth = (cloud_authorization_gateway, cloud_principal, cloud_policy_revision)
    if any(value is not None for value in cloud_auth) and not all(
        value is not None for value in cloud_auth
    ):
        raise TypeError("cloud authorization requires gateway, principal and policy revision together.")
    if any(value is not None for value in cloud_auth) and selected != "hybrid":
        raise ValueError("cloud authorization dependencies are only valid for the hybrid provider.")
    ollama_base_url = str(cfg.get("ollama_base_url", "http://127.0.0.1:11434"))
    needs_local_model_budget = selected in {"unsloth", "llama_cpp", "hybrid"} or (
        selected == "ollama" and _ollama_endpoint_is_loopback(ollama_base_url)
    )
    if needs_local_model_budget:
        profile = resource_profile_builder()
        if not profile.model_loading_allowed:
            raise ValueError(
                f"Local model provider '{selected}' is disabled by the "
                f"'{profile.name}' resource profile; select offline mode or "
                "configure an explicitly remote inference provider."
            )
    if selected == "offline":
        return OfflineProvider()
    if selected == "mock":
        return MockProvider()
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
        model = str(env.get("YUKI_LLAMACPP_MODEL", cfg.get("llama_cpp_model", ""))).strip()
        if not model:
            raise ValueError("Configure llama_cpp_model or YUKI_LLAMACPP_MODEL for local inference.")
        return LlamaCppProvider(
            model,
            base_url=str(env.get("YUKI_LLAMACPP_BASE_URL", cfg.get(
                "llama_cpp_base_url", "http://127.0.0.1:8080/v1"
            ))),
            timeout=timeout,
        )
    if selected == "unsloth":
        model = str(env.get("YUKI_UNSLOTH_MODEL", cfg.get("unsloth_model", ""))).strip()
        if not model:
            raise ValueError("Configure unsloth_model or YUKI_UNSLOTH_MODEL for local inference.")
        return LocalOpenAICompatibleProvider(
            model,
            base_url=str(env.get("YUKI_UNSLOTH_BASE_URL", cfg.get(
                "unsloth_base_url", "http://127.0.0.1:30000/v1"
            ))),
            timeout=timeout,
            environ=env,
        )
    if selected == "gemini":
        return GeminiCLIProvider(
            timeout=timeout,
            max_prompt_chars=cfg.get("gemini_max_prompt_chars", 20000),
            max_output_chars=cfg.get("gemini_max_output_chars", 50000),
        )
    if selected not in {"ollama", "hybrid"}:
        raise ValueError("provider must be one of: offline, openai, ollama, unsloth, llama_cpp, gemini, hybrid (mock is test-only).")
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
