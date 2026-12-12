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
        self._retired_providers: list[Any] = []
        self._closed_providers: list[Any] = []
        self._closed = False
        self._load_persisted_selection()

    def catalog(self) -> list[dict[str, Any]]:
        with self._lock:
            if self._closed:
                raise RuntimeError("provider_runtime_manager_closed")
            return self.catalog_factory(config=self.config, environ=self.environ)

    def select(self, provider_name: str) -> dict[str, Any]:
        if not isinstance(provider_name, str) or len(provider_name) > 32:
            raise ValueError("invalid_provider")
        name = provider_name.strip().lower()
        with self._lock:
            if self._closed:
                raise RuntimeError("provider_runtime_manager_closed")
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
            except Exception as persistence_error:
                close = getattr(candidate, "close", None)
                if callable(close):
                    try:
                        close()
                    except Exception:
                        persistence_error.yuki_cleanup_failures = (candidate,)
                raise
            previous = self.adapter.provider
            self.adapter.provider = candidate
            self.config["provider"] = name
            self._retire_provider(previous)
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
        self.adapter.provider = candidate
        self.config["provider"] = name
        self._retire_provider(previous)

    def _retire_provider(self, provider: Any) -> None:
        if provider is None or provider is self.adapter.provider:
            return
        close = getattr(provider, "close", None)
        if not callable(close):
            return
        # Do not close a provider during selection: an in-flight request may
        # still be using it. Retain it until the owning runtime shuts down.
        if all(provider is not item for item in self._retired_providers):
            self._retired_providers.append(provider)

    def close(self) -> None:
        """Close active and previously retired providers, retaining failures for retry."""
        with self._lock:
            if self._closed:
                return
            resources = [self.adapter.provider, *self._retired_providers]
            remaining = []
            seen = set()
            for resource in resources:
                if (resource is None or id(resource) in seen
                        or any(resource is closed for closed in self._closed_providers)):
                    continue
                seen.add(id(resource))
                close = getattr(resource, "close", None)
                if not callable(close):
                    continue
                try:
                    close()
                except Exception:
                    # Keep failed resources reachable for a later close() retry.
                    remaining.append(resource)
                else:
                    # Remember successes across retries: the active provider is
                    # still referenced by the adapter until shutdown completes.
                    self._closed_providers.append(resource)
            self._retired_providers = remaining
            if remaining:
                raise RuntimeError("Provider runtime manager shutdown was incomplete.")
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
