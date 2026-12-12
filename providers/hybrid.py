"""Explicit per-task hybrid routing with local-first privacy defaults."""
from __future__ import annotations

from contextlib import contextmanager
from threading import Condition, RLock


class HybridProvider:
    @property
    def supports_concurrent_calls(self):
        # A wrapper is only as concurrency-safe as both delegated adapters.
        return (
            getattr(self.local_provider, "supports_concurrent_calls", False) is True
            and (
                self.cloud_provider is None
                or getattr(self.cloud_provider, "supports_concurrent_calls", False) is True
            )
        )
    """Route explicitly named cloud tasks to cloud; all other work stays local.

    Child provider lifecycle is external by default and can be transferred to
    this wrapper with owns_providers=True. Owned children are closed only after
    active operations drain, and successful child closes are never repeated.
    """

    def __init__(self, local_provider, cloud_provider=None, *, cloud_tasks=(), owns_providers=False):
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
        if not isinstance(owns_providers, bool):
            raise TypeError("owns_providers must be a boolean.")
        self.local_provider = local_provider
        self.cloud_provider = cloud_provider
        self.cloud_tasks = frozenset(normalized)
        self._owns_providers = owns_providers
        self._closed = False
        self._closing = False
        self._cleanup_failed = False
        self._active_operations = 0
        self._closed_children = []
        self._condition = Condition(RLock())

    @contextmanager
    def _operation(self):
        """Keep child adapters alive for the complete delegated operation."""
        with self._condition:
            while self._closing:
                self._condition.wait()
            if self._closed or self._cleanup_failed:
                raise RuntimeError("Hybrid provider is closed or cleanup is incomplete.")
            self._active_operations += 1
        try:
            yield
        finally:
            with self._condition:
                self._active_operations -= 1
                self._condition.notify_all()

    def is_available(self):
        with self._operation():
            try:
                return self.local_provider.is_available() is True
            except Exception:
                return False

    def probe(self) -> bool:
        """Probe configured routes without generating model output."""
        with self._operation():
            local_probe = getattr(self.local_provider, "probe", None)
            if not callable(local_probe) or local_probe() is not True:
                return False
            if not self.cloud_tasks:
                return True
            cloud_probe = getattr(self.cloud_provider, "probe", None)
            return callable(cloud_probe) and cloud_probe() is True

    def generate(self, prompt: str) -> str:
        """Default route is local; callers must opt in to a named cloud task."""
        return self.generate_for("general", prompt)

    def generate_for(self, task: str, prompt: str) -> str:
        with self._operation():
            if not isinstance(task, str) or not task.strip():
                raise ValueError("A task name is required.")
            task_key = task.strip().lower()
            if task_key in self.cloud_tasks:
                if self.cloud_provider is None:
                    raise RuntimeError("This task is cloud-routed but no cloud provider is configured.")
                try:
                    if self.cloud_provider.is_available() is not True:
                        raise RuntimeError("Cloud provider is not available.")
                except Exception as exc:
                    raise RuntimeError("Cloud provider is not available.") from exc
                return self.cloud_provider.generate(prompt)
            try:
                if self.local_provider.is_available() is not True:
                    raise RuntimeError("Local provider is not available; cloud fallback is disabled.")
            except Exception as exc:
                raise RuntimeError("Local provider is not available; cloud fallback is disabled.") from exc
            return self.local_provider.generate(prompt)

    def close(self) -> None:
        """Drain active operations, then close only children owned by this router."""
        with self._condition:
            while self._closing:
                self._condition.wait()
            if self._closed:
                return
            self._closing = True
            while self._active_operations:
                self._condition.wait()
            if not self._owns_providers:
                self._closed = True
                self._closing = False
                self._condition.notify_all()
                return

            errors = []
            seen = set()
            for provider in (self.cloud_provider, self.local_provider):
                if provider is None or id(provider) in seen or any(
                    provider is closed for closed in self._closed_children
                ):
                    continue
                seen.add(id(provider))
                close = getattr(provider, "close", None)
                if not callable(close):
                    self._closed_children.append(provider)
                    continue
                try:
                    close()
                    self._closed_children.append(provider)
                except Exception as exc:
                    errors.append(exc)

            if errors:
                # Some children may already be closed. Never reopen routing after
                # partial teardown; only a subsequent close() retry is permitted.
                self._cleanup_failed = True
                self._closing = False
                self._condition.notify_all()
                raise RuntimeError("One or more owned hybrid providers could not be closed.") from errors[0]
            self._closed = True
            self._closing = False
            self._condition.notify_all()
