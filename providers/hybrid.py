"""Explicit per-task hybrid routing with local-first privacy defaults."""
from __future__ import annotations

import hashlib
from threading import RLock

from core.authorization import AuthorizationRequest, AuthorizationPolicy, Principal
from core.authorization_gateway import AuthorizationGateway


class HybridProvider:
    """Keep default and compatibility generation local; audit cloud authorization centrally.

    Classification and consent arguments are policy inputs, not credentials.
    Cloud generation additionally requires a trusted Principal and the shared
    AuthorizationGateway from host composition. The gateway audits every
    decision and fails closed when its policy or audit writer is unavailable.
    """

    def __init__(
        self, local_provider, cloud_provider=None, *, cloud_tasks=(),
        cloud_authorization_gateway=None, cloud_principal=None,
        cloud_policy_revision=None, owns_providers=False,
    ):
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
        supplied = (
            cloud_authorization_gateway is not None,
            cloud_principal is not None,
            cloud_policy_revision is not None,
        )
        if any(supplied) and not all(supplied):
            raise TypeError("cloud authorization requires gateway, principal and policy revision together.")
        if cloud_authorization_gateway is not None and not isinstance(
            cloud_authorization_gateway, AuthorizationGateway
        ):
            raise TypeError("cloud_authorization_gateway must be an AuthorizationGateway.")
        if cloud_principal is not None and not isinstance(cloud_principal, Principal):
            raise TypeError("cloud_principal must be a trusted Principal.")
        if cloud_policy_revision is not None and (
            not isinstance(cloud_policy_revision, str)
            or not cloud_policy_revision.strip()
            or cloud_policy_revision != cloud_policy_revision.strip()
            or len(cloud_policy_revision) > 128
        ):
            raise ValueError("cloud_policy_revision must be bounded, trimmed text.")
        if not isinstance(owns_providers, bool):
            raise TypeError("owns_providers must be a boolean.")
        self.local_provider = local_provider
        self.cloud_provider = cloud_provider
        self.cloud_tasks = frozenset(normalized)
        self._cloud_authorization_gateway = cloud_authorization_gateway
        self._cloud_principal = cloud_principal
        self._cloud_policy_revision = cloud_policy_revision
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
        """Keep the compatibility API local-only; use generate_classified for cloud.

        A task allowlist or caller-supplied boolean is not authorization. The
        classified path additionally requires a trusted host gateway and a
        request-bound consent reference before dispatching to a cloud provider.
        """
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

    def _require_cloud_authorization(
        self, task: str, prompt: str, classification: str, consent_id: str | None,
    ) -> None:
        gateway = self._cloud_authorization_gateway
        if gateway is None:
            raise PermissionError("trusted_cloud_authorization_unavailable")
        if (
            not isinstance(consent_id, str) or not consent_id.strip()
            or consent_id != consent_id.strip() or len(consent_id) > 128
        ):
            raise PermissionError("trusted_cloud_consent_reference_required")
        prompt_digest = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
        provider_identity = self._cloud_provider_identity(self.cloud_provider)
        provider_digest = hashlib.sha256(provider_identity.encode("utf-8")).hexdigest()
        request = AuthorizationRequest(
            principal=self._cloud_principal,
            action="provider:cloud_generate",
            resource=(
                "cloud:class:" + classification
                + ":provider-sha256:" + provider_digest
                + ":prompt-sha256:" + prompt_digest
            ),
            risk="high",
            task_id=task,
            approval_id=consent_id,
            expected_policy_revision=self._cloud_policy_revision,
        )
        try:
            gateway.require(request)
        except Exception as exc:
            raise PermissionError("trusted_cloud_authorization_denied") from exc

    def generate_classified(
        self,
        task: str,
        prompt: str,
        *,
        data_classification: str,
        cloud_consent: bool = False,
        cloud_consent_id: str | None = None,
        required_capabilities=("text",),
        local_capabilities=("text",),
        cloud_capabilities=("text",),
    ) -> str:
        """Generate locally or use cloud after a durable, request-bound policy decision.

        The host must inject the same audited AuthorizationGateway used by the
        application runtime and a Principal resolved from trusted identity state.
        The gateway policy must validate the user's explicit cloud-export consent,
        task, classification, principal permissions and current policy revision.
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
            self._require_cloud_authorization(
                task.strip().lower(), prompt, decision.data_classification,
                cloud_consent_id,
            )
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
