from __future__ import annotations

import subprocess

import pytest

from core.sandbox_executor import DockerSandboxExecutor
from core.sandbox_runtime import SandboxRuntimeError


def test_legacy_execute_fails_closed_without_spawning_docker(monkeypatch):
    executor = object.__new__(DockerSandboxExecutor)
    spawned = []

    def unexpected_process(*args, **kwargs):
        spawned.append((args, kwargs))
        raise AssertionError("legacy sandbox execution must not spawn a process")

    monkeypatch.setattr(subprocess, "Popen", unexpected_process)
    monkeypatch.setattr(subprocess, "run", unexpected_process)

    with pytest.raises(SandboxRuntimeError, match="direct sandbox execution is disabled"):
        executor.execute(
            policy=object(),
            image="example.invalid/yuki@sha256:" + "a" * 64,
            workspace="/tmp/workspace",
            command=("id",),
        )

    assert spawned == []
