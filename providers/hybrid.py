"""Explicit per-task hybrid routing with local-first privacy defaults."""
from __future__ import annotations

import hashlib
from threading import RLock


class HybridProvider:
    """Keep default and compatibility generation local; gate cloud by trusted authorization.

    A cloud task allowlist, caller-supplied classification, and boolean consent
    are policy inputs, not proof of authorization. Cloud dispatch additionally
    requires a host-injected authorizer bound to the exact prompt digest and
    destination. Without that trusted dependency, cloud routing is disabled.
    """

    def __init__(self, local_provider, cloud_provider=None, *, cloud_tasks=(),
                 cloud_authorizer=None, owns_providers=False):
        if not callable(getattr(local_provider, "generate", None)) or not callable(
            getattr(local_provider, "is_available", None)
        ):
            raise TypeError("A compatible local provider is required.")
        if cloud_provider is not None and (
            not callable(getattr(cloud_provider, "generate", None))
            or not callable(getattr(cloud_provider, "is_available", None))
        ):
            raise TypeError("Cloud provider must implement generate() and is_available().")
        if isinstance(cloud_tasks, str):
            raise TypeError("cloud_tasks must be an iterable of task names, not a string.")
        normalized = set()
        for task in cloud_tasks:
            if not isinstance(task, str) or not task.strip():
                raise ValueError("Cloud task names must be non-empty strings.")
            normalized.add(task.strip().lower())
        if cloud_authorizer is not None and not callable(cloud_authorizer):
            raise TypeError("cloud_authorizer must be a trusted callable when provided.")
        if not isinstance(owns_providers, bool):
            raise TypeError("owns_providers must be a boolean.")
        self.local_provider = local_provider
        self.cloud_provider = cloud_provider
        self.cloud_tasks = frozenset(normalized)
        self._cloud_authorizer = cloud_authorizer
        self._owns_providers = owns_providers
        self._closed = False
        self._close_lock = RLock()

    def is_available(self):
        if self._closed:
            return False
        try:
            return self.local_provider.is_available() is True
        except Exception:
            return False

    def generate(self, prompt: str) -> str:
        """Default route is local; callers must opt in to a named cloud task."""
        if self._closed:
            raise RuntimeError("Hybrid provider is closed.")
        try:
            if self.local_provider.is_available() is not True:
                raise RuntimeError("Local provider is not available; cloud fallback is disabled.")
        except Exception as exc:
            raise RuntimeError("Local provider is not available; cloud fallback is disabled.") from exc
        return self.local_provider.generate(prompt)

    def generate_for(self, task: str, prompt: str) -> str:
        """Compatibility entry point that is deliberately local-only."""
        if not isinstance(task, str) or not task.strip():
            raise ValueError("A task name is required.")
        return self.generate(prompt)

    @staticmethod
    def _cloud_provider_identity(provider) -> str:
        """Return a non-secret destination identity for authorization binding."""
        provider_type = type(provider)
        model = getattr(provider, "model", None)
        endpoint = getattr(provider, "base_url", None)
        for value, label in ((model, "model"), (endpoint, "endpoint")):
            if value is not None and (
                not isinstance(value, str) or not value.strip() or len(value) > 2048
            ):
                raise RuntimeError("Cloud provider " + label + " identity is invalid.")
        return "|".join((
            provider_type.__module__ + "." + provider_type.__qualname__,
            model or "unspecified-model",
            endpoint or "unspecified-endpoint",
        ))

    def generate_classified(
        self,
        task: str,
        prompt: str,
        *,
        data_classification: str,
        cloud_consent: bool = False,
        required_capabilities=("text",),
        local_capabilities=("text",),
        cloud_capabilities=("text",),
    ) -> str:
        """Generate locally or use cloud only after trusted request-bound authorization.

        The authorizer is supplied by trusted host composition. It must independently
        validate the actor, task, classification, explicit consent, expiry and
        destination, and bind approval to the supplied immutable prompt digest.
        Ordinary call arguments alone never authorize cloud dispatch.
        """
        from providers.routing_policy import decide_provider_route

        if self._closed:
            raise RuntimeError("Hybrid provider is closed.")
        if not isinstance(prompt, str):
            raise TypeError("prompt must be text.")
        try:
            local_available = self.local_provider.is_available() is True
        except Exception:
            local_available = False
        try:
            cloud_available = (
                self.cloud_provider is not None
                and self.cloud_provider.is_available() is True
            )
        except Exception:
            cloud_available = False

        decision = decide_provider_route(
            task=task,
            data_classification=data_classification,
            cloud_task_allowlist=self.cloud_tasks,
            cloud_consent=cloud_consent,
            local_available=local_available,
            cloud_available=cloud_available,
            required_capabilities=required_capabilities,
            local_capabilities=local_capabilities,
            cloud_capabilities=cloud_capabilities,
        )
        if not decision.allowed:
            raise RuntimeError(
                "No provider is authorized and capable for this task: "
                + decision.reason
            )
        if decision.provider == "cloud":
            if self._cloud_authorizer is None:
                raise PermissionError("trusted_cloud_authorization_unavailable")
            prompt_digest = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
            provider_identity = self._cloud_provider_identity(self.cloud_provider)
            try:
                authorized = self._cloud_authorizer(
                    task=task.strip().lower(),
                    prompt_sha256=prompt_digest,
                    provider_identity=provider_identity,
                    data_classification=decision.data_classification,
                    cloud_consent=cloud_consent,
                )
            except Exception as exc:
                raise PermissionError("trusted_cloud_authorization_failed") from exc
            if authorized is not True:
                raise PermissionError("trusted_cloud_authorization_denied")
            return self.cloud_provider.generate(prompt)
        return self.local_provider.generate(prompt)

    def close(self) -> None:
        """Close child providers only when ownership was explicitly transferred."""
        with self._close_lock:
            if self._closed:
                return
            if not self._owns_providers:
                self._closed = True
                return
            errors = []
            seen = set()
            for provider in (self.cloud_provider, self.local_provider):
                if provider is None or id(provider) in seen:
                    continue
                seen.add(id(provider))
                close = getattr(provider, "close", None)
                if callable(close):
                    try:
                        close()
                    except Exception as exc:
                        errors.append(exc)
            if errors:
                raise RuntimeError("One or more owned hybrid providers could not be closed.") from errors[0]
            self._closed = True
