"""Admin-controlled, persistent provider selection for a single Yuki runtime.

Selection is process-wide (not per-user). Only administrators can change it.
Only implemented providers whose local prerequisites are ready are selectable.
The selection file contains a provider identifier only, never credentials.
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
from pathlib import Path
from typing import Any, Callable, Mapping

from providers.catalog import build_provider_catalog
from providers.factory import create_provider


class ProviderRuntimeManager:
    """Safely switch the shared provider adapter and persist the selected ID."""

    def __init__(
        self,
        config: dict[str, Any],
        adapter: Any,
        state_path: str | Path,
        *,
        environ: Mapping[str, str] | None = None,
        provider_factory: Callable[..., Any] = create_provider,
        catalog_factory: Callable[..., list[dict[str, Any]]] = build_provider_catalog,
    ):
        if not isinstance(config, dict):
            raise TypeError("config must be a dictionary")
        if adapter is None or not hasattr(adapter, "provider"):
            raise TypeError("adapter must expose a provider attribute")
        if not callable(provider_factory) or not callable(catalog_factory):
            raise TypeError("provider and catalog factories must be callable")
        self.config = config
        self.adapter = adapter
        self.state_path = Path(state_path).expanduser()
        self.environ = os.environ if environ is None else environ
        self.provider_factory = provider_factory
        self.catalog_factory = catalog_factory
        self._lock = threading.RLock()
        self._closed = False
        self._owned_providers: list[Any] = []
        self._closed_provider_ids: set[int] = set()
        self._load_persisted_selection()

    def create_selected_adapter(self, *, allow_cloud: bool = False):
        """Return a non-owning text adapter that follows provider switches.

        Specialist handlers retain this adapter, not a snapshot of the currently
        selected provider, so subsequent administrator selections take effect
        without rebuilding the worker runtime.
        """
        if type(allow_cloud) is not bool:
            raise ValueError("allow_cloud must be a boolean.")
        manager = self
        from threading import local
        generation_context = local()

        def require_route_permission() -> None:
            name = manager.config.get("provider")
            if not isinstance(name, str) or not name.strip():
                raise LookupError("selected_provider_unavailable")
            try:
                entries = manager.catalog_factory(
                    config=manager.config, environ=manager.environ,
                )
                selected = next(
                    (item for item in entries if item.get("name") == name.strip().lower()),
                    None,
                )
            except Exception:
                raise LookupError("selected_provider_privacy_classification_unavailable") from None
            if selected is None or selected.get("implemented") is not True:
                raise LookupError("selected_provider_unavailable")
            privacy = selected.get("privacy")
            if privacy == "local_runtime":
                return
            if privacy == "task_policy" and not allow_cloud:
                # Hybrid routing is safe without the cloud grant only when its
                # own immutable route table contains no cloud tasks.
                provider = getattr(manager.adapter, "provider", None)
                cloud_tasks = getattr(provider, "cloud_tasks", None)
                if isinstance(cloud_tasks, (set, frozenset)) and not cloud_tasks:
                    return
            if allow_cloud and privacy in {
                "cloud_provider", "third_party_gateway",
                "local_or_configured_endpoint", "task_policy",
            }:
                return
            raise LookupError("cloud provider requires explicit opt-in")

        class SelectedProviderTextAdapter:
            def begin_generation_observation(self) -> None:
                """Clear per-thread provider attribution before a specialist invocation."""
                generation_context.provider_id = None
                generation_context.probed_provider_id = None

            def generation_provider_id(self) -> str | None:
                """Return the provider associated with the current generation attempt."""
                return (
                    getattr(generation_context, "provider_id", None)
                    or getattr(generation_context, "probed_provider_id", None)
                )

            def probed_provider_id(self) -> str | None:
                """Return the provider identity captured atomically with the preflight probe."""
                return getattr(generation_context, "probed_provider_id", None)
            def _provider(self):
                with manager._lock:
                    if manager._closed:
                        raise RuntimeError("provider_runtime_closed")
                    require_route_permission()
                    provider = getattr(manager.adapter, "provider", None)
                    if provider is None:
                        raise RuntimeError("selected_provider_unavailable")
                    return provider

            @property
            def provider_id(self) -> str:
                """Return the selected provider's stable catalog ID under the manager lock."""
                with manager._lock:
                    if manager._closed:
                        raise RuntimeError("provider_runtime_closed")
                    require_route_permission()
                    name = manager.config.get("provider")
                    if not isinstance(name, str) or not name.strip():
                        raise RuntimeError("selected_provider_unavailable")
                    return name.strip().lower()

            def probe(self) -> bool:
                """Probe and capture provider identity under the selection lock."""
                try:
                    with manager._lock:
                        if manager._closed:
                            return False
                        require_route_permission()
                        provider = getattr(manager.adapter, "provider", None)
                        name = manager.config.get("provider")
                        if provider is None or not isinstance(name, str) or not name.strip():
                            return False
                        probe = getattr(provider, "probe", None)
                        available = callable(probe) and probe() is True
                        generation_context.probed_provider_id = name.strip().lower()
                        return available
                except Exception:
                    return False

            def is_available(self) -> bool:
                # Specialist handlers call this immediately before generation.
                # Requiring an explicit live probe keeps unsupported providers
                # closed instead of mistaking credentials or executable presence
                # for a reachable, authenticated inference service.
                return self.probe()

            def generate(self, prompt: str) -> str:
                # Hold the manager lock across probe and generation. Otherwise
                # select() could replace/close the provider after a successful
                # probe but before the request, invalidating the health evidence
                # and potentially racing provider shutdown.
                with manager._lock:
                    if manager._closed:
                        raise RuntimeError("provider_runtime_closed")
                    require_route_permission()
                    name = manager.config.get("provider")
                    if not isinstance(name, str) or not name.strip():
                        raise RuntimeError("selected_provider_unavailable")
                    # Capture the selected identity before probing so failed
                    # probes are attributed to the provider that actually failed.
                    generation_context.provider_id = name.strip().lower()
                    provider = getattr(manager.adapter, "provider", None)
                    if provider is None:
                        raise RuntimeError("selected_provider_unavailable")
                    probe = getattr(provider, "probe", None)
                    if not callable(probe) or probe() is not True:
                        raise RuntimeError("selected_provider_live_probe_failed")
                    generate = getattr(provider, "generate", None)
                    if not callable(generate):
                        raise RuntimeError("selected_provider_text_generation_unsupported")
                    return generate(prompt)

        require_route_permission()
        return SelectedProviderTextAdapter()

    def catalog(self) -> list[dict[str, Any]]:
        with self._lock:
            if self._closed:
                raise RuntimeError("provider_runtime_closed")
            return self.catalog_factory(config=self.config, environ=self.environ)

    def select(self, provider_name: str) -> dict[str, Any]:
        if not isinstance(provider_name, str) or len(provider_name) > 32:
            raise ValueError("invalid_provider")
        name = provider_name.strip().lower()
        with self._lock:
            if self._closed:
                raise RuntimeError("provider_runtime_closed")
            entries = self.catalog_factory(config=self.config, environ=self.environ)
            selected = next((item for item in entries if item.get("name") == name), None)
            if selected is None or not selected.get("implemented"):
                raise ValueError("provider_not_implemented")
            if not selected.get("ready"):
                raise ValueError("provider_not_ready")
            candidate_config = dict(self.config)
            candidate_config["provider"] = name
            # Construct before changing either active state or persisted state.
            candidate = self.provider_factory(candidate_config, environ=self.environ)
            try:
                self._persist(name)
            except Exception:
                close_candidate = getattr(candidate, "close", None)
                if callable(close_candidate):
                    close_candidate()
                raise
            self._track_owned_provider(candidate)
            self.adapter.provider = candidate
            self.config["provider"] = name
            return next(
                item for item in self.catalog_factory(config=self.config, environ=self.environ)
                if item.get("name") == name
            )

    def _load_persisted_selection(self) -> None:
        try:
            raw = self.state_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return
        except OSError as exc:
            raise RuntimeError("Cannot read persisted provider selection.") from exc
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise RuntimeError("Persisted provider selection is invalid.") from exc
        if not isinstance(data, dict) or set(data) != {"schema_version", "provider"}:
            raise RuntimeError("Persisted provider selection has an unsupported schema.")
        if data["schema_version"] != 1 or not isinstance(data["provider"], str):
            raise RuntimeError("Persisted provider selection has an unsupported schema.")
        name = data["provider"]
        entries = self.catalog_factory(config=self.config, environ=self.environ)
        selected = next((item for item in entries if item.get("name") == name), None)
        if selected is None or not selected.get("implemented") or not selected.get("ready"):
            raise RuntimeError("Persisted provider is no longer configured and ready; repair provider credentials or remove provider-selection.json.")
        candidate_config = dict(self.config)
        candidate_config["provider"] = name
        try:
            candidate = self.provider_factory(candidate_config, environ=self.environ)
        except Exception as exc:
            raise RuntimeError("Cannot initialize the persisted Yuki provider selection.") from exc
        self._track_owned_provider(candidate)
        self.adapter.provider = candidate
        self.config["provider"] = name

    def _track_owned_provider(self, provider: Any) -> None:
        """Retain manager-created clients until shutdown, including retired ones."""
        if all(existing is not provider for existing in self._owned_providers):
            self._owned_providers.append(provider)

    def _persist(self, name: str) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(
            {"schema_version": 1, "provider": name},
            sort_keys=True, separators=(",", ":"),
        ) + "\n"
        fd, temporary = tempfile.mkstemp(
            prefix=".provider-selection-", suffix=".tmp", dir=str(self.state_path.parent)
        )
        try:
            if hasattr(os, "fchmod"):
                os.fchmod(fd, 0o600)
            else:
                os.chmod(temporary, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.state_path)
            try:
                directory_fd = os.open(self.state_path.parent, os.O_RDONLY)
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
            except OSError:
                # Some platforms/filesystems do not support directory fsync.
                pass
        except Exception:
            try:
                os.unlink(temporary)
            except OSError:
                pass
            raise


    def close(self) -> None:
        """Close every manager-created provider; retain failed handles for retry."""
        with self._lock:
            if self._closed:
                return
            errors: list[Exception] = []
            seen: set[int] = set()
            for provider in reversed(self._owned_providers):
                provider_id = id(provider)
                if provider_id in seen or provider_id in self._closed_provider_ids:
                    continue
                seen.add(provider_id)
                close = getattr(provider, "close", None)
                if not callable(close):
                    self._closed_provider_ids.add(provider_id)
                    continue
                try:
                    close()
                    self._closed_provider_ids.add(provider_id)
                except Exception as exc:
                    errors.append(exc)
            self._closed = all(
                id(provider) in self._closed_provider_ids
                for provider in self._owned_providers
            )
            if errors:
                raise RuntimeError(
                    f"{len(errors)} provider shutdown resource(s) failed; cleanup can be retried."
                ) from errors[0]
