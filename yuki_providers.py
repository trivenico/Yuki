"""Provider registry backed by the same factory used by the application runtime."""
from __future__ import annotations
import os
from contextlib import contextmanager
from itertools import islice
from dataclasses import dataclass
from threading import Condition, RLock
from typing import Callable, Optional
from providers import BaseProvider, create_provider
from providers.gemini_cli import GeminiCLIProvider

@dataclass(frozen=True)
class ProviderInfo:
    name: str
    auth_methods: tuple[str, ...]
    implemented: bool = False

class ProviderManager:
    """Provider capability registry; availability is checked separately from construction."""
    def __init__(self, config=None, *, environ=None):
        self._config = dict(config or {})
        self._environ = os.environ if environ is None else environ
        self._providers: dict[str, ProviderInfo] = {}
        self._lock = RLock()
        self._condition = Condition(self._lock)
        self._active_leases = 0
        self._exclusive_selected_lease = False
        self._waiting_exclusive_selected_leases = 0
        self._switching = False
        self._closing = False
        self._retired_adapters: list[BaseProvider] = []
        self._closed_adapters: list[BaseProvider] = []
        self._closed = False
        self._factories: dict[str, Callable] = {
            "openai": lambda: create_provider({**self._config, "provider": "openai"}, environ=self._environ),
            "gemini": lambda: create_provider({**self._config, "provider": "gemini"}, environ=self._environ),
        }
        configured_provider = self._config.get("provider")
        if configured_provider is None:
            configured_provider = self._environ.get("YUKI_PROVIDER")
        selected_name = (
            str(configured_provider).strip().lower()
            if isinstance(configured_provider, str) and configured_provider.strip()
            else None
        )
        self._selected: Optional[str] = (
            None if selected_name in {"none", "native", "native-only"} else selected_name
        )
        self._selected_adapter: Optional[BaseProvider] = None
        for item in (
            ProviderInfo("openai", ("OPENAI_API_KEY",), True),
            ProviderInfo("ollama", ("local_ollama_runtime",), True),
            ProviderInfo("hybrid", ("local_plus_explicit_cloud_api",), True),
            ProviderInfo("gemini", ("official_gemini_cli_account_login",), True),
            ProviderInfo("anthropic", ("official_api_key_flow_planned",)),
            ProviderInfo("deepseek", ("official_api_key_flow_planned",)),
            ProviderInfo("kimi", ("official_api_key_flow_planned",)),
            ProviderInfo("minimax", ("official_api_key_flow_planned",)),
        ):
            self.register(item)

    def register(self, provider: ProviderInfo, factory=None) -> None:
        with self._lock:
            self._register_locked(provider, factory)

    def _register_locked(self, provider: ProviderInfo, factory=None) -> None:
        if self._closed or self._closing:
            raise RuntimeError("provider_manager_closed")
        if not isinstance(provider, ProviderInfo):
            raise TypeError("provider must be a ProviderInfo instance.")
        key = provider.name.strip().lower()
        if not key:
            raise ValueError("Provider name cannot be empty.")
        if not isinstance(provider.auth_methods, tuple):
            raise TypeError("auth_methods must be a tuple.")
        if factory is not None:
            if not callable(factory):
                raise TypeError("factory must be callable.")
            self._factories[key] = factory
        elif not provider.implemented:
            self._factories.pop(key, None)
        elif key not in self._factories and key not in {"ollama", "hybrid"}:
            raise ValueError("An implemented provider must have an adapter factory.")
        self._providers[key] = ProviderInfo(key, provider.auth_methods, bool(provider.implemented))
        if key == self._selected:
            self._retire_selected_locked()
            self._selected_adapter = None

    def list_providers(self):
        with self._lock:
            return self._list_providers_locked()

    def _list_providers_locked(self):
        return [{
            "name": p.name, "auth_methods": list(p.auth_methods),
            "implemented": p.implemented and (p.name in self._factories or p.name in {"ollama", "hybrid"}),
            "selected": name == self._selected,
        } for name, p in sorted(self._providers.items())]

    def _build_adapter(self, name: str):
        if name in {"ollama", "hybrid"}:
            adapter = create_provider({**self._config, "provider": name}, environ=self._environ)
        else:
            factory = self._factories.get(name)
            if factory is None:
                raise ValueError("Provider is not implemented.")
            adapter = factory()
        if not callable(getattr(adapter, "generate", None)) or not callable(getattr(adapter, "is_available", None)):
            raise TypeError("Provider factory must return an adapter with generate() and is_available().")
        return adapter

    def select(self, name: str) -> str:
        with self._condition:
            while self._switching:
                self._condition.wait()
            if self._closed or self._closing:
                raise RuntimeError("provider_manager_closed")
            self._switching = True
            try:
                return self._select_locked(name)
            finally:
                self._switching = False
                self._condition.notify_all()

    def _select_locked(self, name: str) -> str:
        if self._closed:
            raise RuntimeError("provider_manager_closed")
        while self._active_leases:
            self._condition.wait()
        if not isinstance(name, str) or not name.strip():
            return "Provide a provider name."
        key = name.strip().lower()
        if key in {"none", "native", "native-only"}:
            self._retire_selected_locked()
            self._selected = None
            self._selected_adapter = None
            return "Selected native-only mode; no external model provider is configured."
        info = self._providers.get(key)
        if info is None:
            return f"Unknown provider: {key}"
        if not info.implemented or (key not in self._factories and key not in {"ollama", "hybrid"}):
            return f"{key} is registered but not implemented. Yuki will keep using its current provider."
        try:
            adapter = self._build_adapter(key)
        except Exception as exc:
            return f"Cannot select {key}: provider configuration or construction failed ({type(exc).__name__})."
        # Commit provider selection and its adapter together. A second factory call
        # could fail after the selected name changed, leaving status and runtime split.
        self._retire_selected_locked()
        self._selected = key
        self._selected_adapter = adapter
        return f"Selected provider: {key}"

    def create_selected_adapter(self) -> Optional[BaseProvider]:
        with self._lock:
            return self._create_selected_adapter_locked()

    def _create_selected_adapter_locked(self) -> Optional[BaseProvider]:
        if self._closed or self._closing:
            raise RuntimeError("provider_manager_closed")
        if not self._selected:
            return None
        if self._selected_adapter is None:
            self._selected_adapter = self._build_adapter(self._selected)
        return self._selected_adapter


    @contextmanager
    def lease_selected_adapter(self):
        """Lease the selected provider without serializing concurrent invocations."""
        with self._condition:
            while (self._switching or self._exclusive_selected_lease
                   or self._waiting_exclusive_selected_leases):
                self._condition.wait()
            if self._closing or self._closed:
                raise RuntimeError("provider_manager_closed")
            adapter = self._create_selected_adapter_locked()
            if adapter is None:
                raise RuntimeError("No provider is selected.")
            concurrent_safe = getattr(adapter, "supports_concurrent_calls", False) is True
            if not concurrent_safe:
                # Once an exclusive caller queues, stop admitting new shared
                # leases so a steady stream of safe calls cannot starve it.
                self._waiting_exclusive_selected_leases += 1
                try:
                    while self._active_leases or self._switching:
                        self._condition.wait()
                        if self._closing or self._closed:
                            raise RuntimeError("provider_manager_closed")
                    if self._closing or self._closed:
                        raise RuntimeError("provider_manager_closed")
                    self._exclusive_selected_lease = True
                finally:
                    self._waiting_exclusive_selected_leases -= 1
                    self._condition.notify_all()
            self._active_leases += 1
        try:
            yield adapter
        finally:
            with self._condition:
                self._active_leases -= 1
                if not concurrent_safe:
                    self._exclusive_selected_lease = False
                self._condition.notify_all()

    @contextmanager
    def lease_routed_adapter(self, *, required=("text",), preference=(), allow_cloud=False):
        """Own a short-lived routed adapter for exactly one invocation."""
        with self._condition:
            while self._switching:
                self._condition.wait()
            if self._closing or self._closed:
                raise RuntimeError("provider_manager_closed")
            adapter = self.create_routed_adapter(
                required=required, preference=preference, allow_cloud=allow_cloud,
            )
            self._active_leases += 1
        def close_or_retain():
            close = getattr(adapter, "close", None)
            if not callable(close):
                return
            try:
                close()
            except Exception:
                # A failed temporary-adapter close remains manager-owned so
                # ProviderManager.close() can retry it after all leases drain.
                with self._condition:
                    if (all(adapter is not item for item in self._retired_adapters)
                            and all(adapter is not item for item in self._closed_adapters)):
                        self._retired_adapters.append(adapter)
                raise

        try:
            try:
                yield adapter
            except BaseException as primary_error:
                try:
                    close_or_retain()
                except Exception as cleanup_error:
                    failures = list(getattr(primary_error, "yuki_cleanup_failures", ()))
                    failures.append(cleanup_error)
                    try:
                        primary_error.yuki_cleanup_failures = tuple(failures)
                    except Exception:
                        add_note = getattr(primary_error, "add_note", None)
                        if callable(add_note):
                            add_note(
                                "Routed provider cleanup also failed: "
                                f"{type(cleanup_error).__name__}"
                            )
                raise
            else:
                close_or_retain()
        finally:
            with self._condition:
                self._active_leases -= 1
                self._condition.notify_all()

    def _retire_selected_locked(self) -> None:
        previous = self._selected_adapter
        if previous is not None and all(previous is not item for item in self._retired_adapters):
            self._retired_adapters.append(previous)

    def close(self) -> None:
        """Close selected and retired providers after active leases have drained."""
        with self._condition:
            while self._switching or self._closing:
                self._condition.wait()
            if self._closed:
                return
            self._closing = True
            while self._active_leases:
                self._condition.wait()
            resources = [self._selected_adapter, *self._retired_adapters]
            remaining = []
            seen = set()
            for adapter in resources:
                if (adapter is None or id(adapter) in seen
                        or any(adapter is closed for closed in self._closed_adapters)):
                    continue
                seen.add(id(adapter))
                close = getattr(adapter, "close", None)
                if not callable(close):
                    continue
                try:
                    close()
                except Exception:
                    remaining.append(adapter)
                else:
                    # Successful closes must not be repeated if another adapter
                    # fails and shutdown is retried.
                    self._closed_adapters.append(adapter)
            self._retired_adapters = remaining
            if remaining:
                self._closing = False
                self._condition.notify_all()
                raise RuntimeError("provider_manager_shutdown_incomplete")
            self._selected_adapter = None
            self._selected = None
            self._closed = True
            self._closing = False
            self._condition.notify_all()

    def probe_provider(self, name: str) -> bool:
        with self._lock:
            if self._closed or self._closing:
                return False
            return self._probe_provider_locked(name)

    def _probe_provider_locked(self, name: str) -> bool:
        """Probe one configured provider without changing the active selection.

        A fresh adapter is constructed for the named provider, checked once,
        and closed when it owns resources. Probe errors fail closed and never
        mutate the process-wide selected provider.
        """
        if not isinstance(name, str) or not name.strip():
            raise ValueError("provider name is required.")
        key = name.strip().lower()
        info = self._providers.get(key)
        if info is None or not info.implemented:
            return False
        adapter = None
        try:
            adapter = self._build_adapter(key)
            probe = getattr(adapter, "probe", None)
            # is_available() is only a configuration/readiness hint for some
            # providers (for example, API-key presence or CLI installation).
            # It must never be promoted to live provider health.
            return callable(probe) and probe() is True
        except Exception:
            return False
        finally:
            close = getattr(adapter, "close", None)
            if callable(close) and adapter is not self._selected_adapter:
                try:
                    close()
                except Exception:
                    # Probe health and resource cleanup are separate outcomes:
                    # retain the adapter for shutdown retry without rewriting
                    # the probe result or hiding a probe failure.
                    if (all(adapter is not item for item in self._retired_adapters)
                            and all(adapter is not item for item in self._closed_adapters)):
                        self._retired_adapters.append(adapter)

    def create_selected_agent_model(self):
        """Return the selected provider through the bounded agent chat contract.

        Text-only providers (Gemini CLI and hybrid routing) are rejected rather
        than silently flattening transcripts or routing tool requests elsewhere.
        """
        from providers.agent_adapter import ProviderAgentAdapter

        with self.lease_selected_adapter() as provider:
            if not callable(getattr(provider, "generate_chat", None)):
                selected = self._selected
                raise RuntimeError(
                    f"Selected provider '{selected}' does not support structured agent chat."
                )
        # The returned model reacquires the current selected provider for every
        # call. It does not retain an adapter that can be retired by selection
        # changes or closed underneath an in-flight stream.
        return ProviderAgentAdapter(provider_lease=self.lease_selected_adapter)

    def current(self) -> Optional[ProviderInfo]:
        with self._lock:
            return self._providers.get(self._selected)

    def catalog(self):
        """Return sanitized provider/model metadata without making network calls."""
        with self._lock:
            if self._closed or self._closing:
                raise RuntimeError("provider_manager_closed")
            from providers.catalog import build_provider_catalog
            return build_provider_catalog(
                config=self._config, environ=self._environ, provider_manager=self
            )

    def routing_registry(self):
        """Return a capability-filtered registry for explicit, policy-aware routing."""
        from providers.capabilities import registry_from_catalog
        return registry_from_catalog(self.catalog())

    def create_routed_adapter(self, *, required=("text",), preference=(), allow_cloud=False):
        with self._lock:
            if self._closed or self._closing:
                raise RuntimeError("provider_manager_closed")
            return self._create_routed_adapter_locked(
                required=required, preference=preference, allow_cloud=allow_cloud,
            )

    def _create_routed_adapter_locked(self, *, required=("text",), preference=(), allow_cloud=False):
        """Create an explicitly routed adapter; caller owns its lifecycle.

        Cloud providers require allow_cloud=True. The capability catalog is
        metadata-only; this method performs the selected adapter's availability
        check before returning it. A failed check is terminal for this route.
        """
        if isinstance(preference, (str, bytes)):
            raise TypeError("preference must be an iterable of provider names, not text.")
        try:
            preferences = tuple(islice(iter(preference), 33))
        except TypeError as exc:
            raise TypeError("preference must be iterable.") from exc
        if len(preferences) > 32:
            raise ValueError("at most 32 provider preferences are allowed.")
        selected = self.routing_registry().route(
            required=required, preference=preferences, allow_cloud=allow_cloud,
            strict_preference=bool(preferences),
        )
        adapter = self._build_adapter(selected.provider)
        try:
            available = adapter.is_available()
        except Exception:
            available = False
        if available is not True:
            route_error = RuntimeError(
                f"Routed provider '{selected.provider}' is not available; no fallback was attempted."
            )
            close = getattr(adapter, "close", None)
            if callable(close):
                try:
                    close()
                except Exception as cleanup_error:
                    # The route remains unavailable, but the failed close is
                    # still manager-owned and retried by close().
                    if (all(adapter is not item for item in self._retired_adapters)
                            and all(adapter is not item for item in self._closed_adapters)):
                        self._retired_adapters.append(adapter)
                    failures = list(getattr(route_error, "yuki_cleanup_failures", ()))
                    failures.append(cleanup_error)
                    route_error.yuki_cleanup_failures = tuple(failures)
            raise route_error
        return adapter
