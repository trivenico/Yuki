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


class _SelectedProviderAdapter:
    """Resolve the manager's currently selected provider on each invocation."""

    def __init__(self, manager: "ProviderRuntimeManager") -> None:
        self._manager = manager
        self._generation_context = threading.local()

    def begin_generation_observation(self) -> None:
        """Clear provider attribution before each specialist invocation."""
        self._generation_context.provider_id = None
        self._generation_context.probed_provider_id = None

    def current_provider_id(self) -> str:
        """Return the current selected provider's stable ID."""
        return self._manager.current_selection()[0]

    def generation_provider_id(self) -> str | None:
        """Return the provider pinned to this thread's generation attempt."""
        return (
            getattr(self._generation_context, "provider_id", None)
            or getattr(self._generation_context, "probed_provider_id", None)
        )

    def probed_provider_id(self) -> str | None:
        """Return the provider pinned to this thread's preflight probe."""
        return getattr(self._generation_context, "probed_provider_id", None)

    def resolve_provider(self):
        """Return the current provider, rejecting use after manager shutdown."""
        return self._manager.current_provider()

    def probe(self) -> bool:
        """Probe one pinned provider and retain its exact identity for telemetry."""
        provider, provider_id = self._manager._acquire_provider_call_with_identity()
        # Pin attribution before invoking provider code: is_available() may
        # raise, but telemetry must still identify the provider we actually probed.
        self._generation_context.probed_provider_id = provider_id
        try:
            check = getattr(provider, "is_available", None)
            if not callable(check):
                raise RuntimeError("selected_provider_availability_unsupported")
            available = check()
            if type(available) is not bool:
                raise RuntimeError("selected_provider_availability_result_invalid")
            self._generation_context.probed_provider_id = provider_id
            return available
        finally:
            self._manager._release_provider_call(provider)

    def is_available(self) -> bool:
        """Probe the currently selected provider and capture its identity."""
        return self.probe()

    def generate(self, prompt: str) -> str:
        """Pin the provider for this request while allowing concurrent calls."""
        manager = self._manager
        provider, provider_id = manager._acquire_provider_call_with_identity()
        self._generation_context.provider_id = provider_id
        try:
            generate = getattr(provider, "generate", None)
            if not callable(generate):
                raise RuntimeError("selected_provider_text_generation_unsupported")
            result = generate(prompt)
            if not isinstance(result, str):
                raise RuntimeError("selected_provider_generation_result_invalid")
            return result
        finally:
            manager._release_provider_call(provider)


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
        self._condition = threading.Condition(self._lock)
        self._active_provider_calls: dict[int, int] = {}
        self._closing = False
        self._closed = False
        self._owned_providers: list[Any] = []
        self._closed_provider_ids: set[int] = set()
        self._load_persisted_selection()

    def _acquire_provider_call(self):
        """Pin the current provider and register an in-flight operation."""
        with self._condition:
            if self._closing or self._closed:
                raise RuntimeError("provider_runtime_closed")
            provider = getattr(self.adapter, "provider", None)
            if provider is None:
                raise RuntimeError("selected_provider_unavailable")
            provider_id = id(provider)
            self._active_provider_calls[provider_id] = (
                self._active_provider_calls.get(provider_id, 0) + 1
            )
            return provider

    def _acquire_provider_call_with_identity(self):
        """Pin the active provider and its ID from one selection snapshot."""
        with self._condition:
            if self._closing or self._closed:
                raise RuntimeError("provider_runtime_closed")
            provider = getattr(self.adapter, "provider", None)
            provider_id = self.config.get("provider")
            if provider is None or not isinstance(provider_id, str) or not provider_id.strip():
                raise RuntimeError("selected_provider_unavailable")
            key = id(provider)
            self._active_provider_calls[key] = self._active_provider_calls.get(key, 0) + 1
            return provider, provider_id.strip().lower()

    def _release_provider_call(self, provider: Any) -> None:
        """Release a provider pin and wake shutdown when it becomes idle."""
        with self._condition:
            provider_id = id(provider)
            active = self._active_provider_calls.get(provider_id, 0)
            if active <= 1:
                self._active_provider_calls.pop(provider_id, None)
            else:
                self._active_provider_calls[provider_id] = active - 1
            self._condition.notify_all()

    def current_provider(self):
        """Return the active provider while holding the selection lock."""
        with self._lock:
            if self._closing or self._closed:
                raise RuntimeError("provider_runtime_closed")
            provider = getattr(self.adapter, "provider", None)
            if provider is None:
                raise RuntimeError("selected_provider_unavailable")
            return provider

    def current_selection(self) -> tuple[str, Any]:
        """Read provider ID and provider object as one consistent snapshot."""
        with self._lock:
            if self._closing or self._closed:
                raise RuntimeError("provider_runtime_closed")
            provider_id = self.config.get("provider")
            provider = getattr(self.adapter, "provider", None)
            if not isinstance(provider_id, str) or not provider_id.strip() or provider is None:
                raise RuntimeError("selected_provider_unavailable")
            return provider_id.strip().lower(), provider

    def create_selected_adapter(self):
        """Create a lazy adapter that follows explicit provider switches."""
        with self._lock:
            if self._closing or self._closed:
                raise RuntimeError("provider_runtime_closed")
            return _SelectedProviderAdapter(self)

    def catalog(self) -> list[dict[str, Any]]:
        with self._lock:
            if self._closing or self._closed:
                raise RuntimeError("provider_runtime_closed")
            return self.catalog_factory(config=self.config, environ=self.environ)

    def select(self, provider_name: str) -> dict[str, Any]:
        if not isinstance(provider_name, str) or len(provider_name) > 32:
            raise ValueError("invalid_provider")
        name = provider_name.strip().lower()
        with self._lock:
            if self._closing or self._closed:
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
        """Close every manager-created provider; retain failures for safe retry."""
        with self._lock:
            if self._closed:
                return
            self._closing = True
            while self._active_provider_calls:
                self._condition.wait()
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
