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
from contextlib import contextmanager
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
        self._retired_providers: list[Any] = []
        self._active_leases: dict[int, int] = {}
        self._closed_provider_ids: set[int] = set()
        self._closing = False
        self._closed = False
        self._load_persisted_selection()

    @contextmanager
    def lease_provider(self):
        """Pin the active provider until the caller exits this context."""
        with self._lock:
            if self._closed or self._closing:
                raise RuntimeError("provider runtime manager is closed or shutting down")
            provider = self.adapter.provider
            if provider is None:
                raise RuntimeError("no active provider is configured")
            identity = id(provider)
            self._active_leases[identity] = self._active_leases.get(identity, 0) + 1
        try:
            yield provider
        finally:
            with self._lock:
                remaining = self._active_leases.get(identity, 0) - 1
                if remaining > 0:
                    self._active_leases[identity] = remaining
                else:
                    self._active_leases.pop(identity, None)

    def create_selected_adapter(self):
        """Return the currently selected provider for a request-scoped lease."""
        with self._lock:
            if self._closed or self._closing:
                raise RuntimeError("provider runtime manager is closed or shutting down")
            provider = self.adapter.provider
            if provider is None:
                raise RuntimeError("no active provider is configured")
            return provider

    @contextmanager
    def lease_adapter(self, provider):
        """Pin a specific current or retired provider for one specialist operation.

        A selection change may retire a provider between adapter selection and
        handler invocation. Retired providers remain valid while the manager is
        open; the lease prevents close() from disposing them mid-operation.
        """
        with self._lock:
            if self._closed or self._closing:
                raise RuntimeError("provider runtime manager is closed or shutting down")
            known = provider is self.adapter.provider or any(
                provider is retired for retired in self._retired_providers
            )
            if not known:
                raise RuntimeError("provider adapter is not owned by this runtime manager")
            identity = id(provider)
            self._active_leases[identity] = self._active_leases.get(identity, 0) + 1
        try:
            yield provider
        finally:
            with self._lock:
                remaining = self._active_leases.get(identity, 0) - 1
                if remaining > 0:
                    self._active_leases[identity] = remaining
                else:
                    self._active_leases.pop(identity, None)

    def catalog(self) -> list[dict[str, Any]]:
        with self._lock:
            if self._closed or self._closing:
                raise RuntimeError("provider runtime manager is closed or shutting down")
            return self.catalog_factory(config=self.config, environ=self.environ)

    def select(self, provider_name: str) -> dict[str, Any]:
        if not isinstance(provider_name, str) or len(provider_name) > 32:
            raise ValueError("invalid_provider")
        name = provider_name.strip().lower()
        with self._lock:
            if self._closed or self._closing:
                raise RuntimeError("provider runtime manager is closed or shutting down")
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
            previous = self.adapter.provider
            if previous is not candidate:
                self._retired_providers.append(previous)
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
        previous = self.adapter.provider
        if previous is not candidate:
            self._retired_providers.append(previous)
        self.adapter.provider = candidate
        self.config["provider"] = name

    def close(self) -> None:
        """Refuse provider cleanup until every active request lease has drained."""
        with self._lock:
            if self._closed:
                return
            self._closing = True
            active = sum(self._active_leases.values())
            if active:
                raise RuntimeError(
                    f"provider shutdown blocked by {active} active provider lease(s); retry close() after drain"
                )
            providers = [self.adapter.provider, *reversed(self._retired_providers)]
            unique = []
            seen = set()
            for provider in providers:
                if provider is not None and id(provider) not in seen:
                    seen.add(id(provider))
                    unique.append(provider)
            failed = []
            errors = []
            for provider in unique:
                if id(provider) in self._closed_provider_ids:
                    continue
                close_provider = getattr(provider, "close", None)
                try:
                    if callable(close_provider):
                        close_provider()
                    self._closed_provider_ids.add(id(provider))
                except Exception as exc:
                    failed.append(provider)
                    errors.append(exc)
            active_provider = self.adapter.provider
            self._retired_providers = [p for p in failed if p is not active_provider]
            if errors:
                raise RuntimeError(f"{len(errors)} provider instance(s) failed to close; retry close()") from errors[0]
            self._retired_providers.clear()
            self._closed = True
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
