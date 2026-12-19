from __future__ import annotations

from pathlib import Path

import pytest

from core.execution_gate_docker import GATE_ENTRYPOINT, build_gate_container_create_argv
from core.sandbox_policy import SandboxPolicy


IMAGE = "python@sha256:" + "a" * 64
CONTAINER = "yuki-" + "b" * 32


def _inputs(tmp_path):
    docker = tmp_path / "docker"
    docker.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    docker.chmod(0o700)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    private = tmp_path / "private-gate"
    private.mkdir(mode=0o700)
    private.chmod(0o700)
    labels = {
        "yuki.managed_by": "yuki",
        "yuki.task_id": "task-1",
        "yuki.worker_id": "worker-1",
        "yuki.owner_sha256": "c" * 64,
        "yuki.profile_id": "profile-1",
        "yuki.image_digest": "sha256:" + "a" * 64,
    }
    return docker, workspace, private, labels


def test_gate_create_argv_uses_fixed_gate_as_pid_one(tmp_path, monkeypatch):
    docker, workspace, private, labels = _inputs(tmp_path)
    monkeypatch.setattr("core.sandbox_runtime.os.getuid", lambda: 1000)
    monkeypatch.setattr("core.sandbox_runtime.os.getgid", lambda: 1000)
    argv = build_gate_container_create_argv(
        docker_binary=str(docker),
        policy=SandboxPolicy().validate(),
        image=IMAGE,
        workspace=str(workspace),
        gate_arguments=("--task", "task-1"),
        private_gate_directory=str(private),
        container_name=CONTAINER,
        apparmor_profile="docker-default",
        container_labels=labels,
    )
    assert argv[0] == str(docker)
    assert argv[1] == "create"
    assert argv[argv.index("--entrypoint") + 1] == GATE_ENTRYPOINT
    assert argv[argv.index("--name") + 1] == CONTAINER
    assert "--init" not in argv
    assert argv[argv.index("--network") + 1] == "none"
    assert any(item.startswith("type=bind,src=") and item.endswith(",dst=/run/yuki-gate,rw") for item in argv)
    assert sum(item == "--label" for item in argv) == 6
    assert argv[-2:] == ["--task", "task-1"]


@pytest.mark.parametrize(
    "changes",
    [
        {"gate_arguments": ("--entrypoint", "/bin/sh")},
        {"container_name": "attacker-controlled"},
        {"apparmor_profile": "bad profile"},
        {"container_labels": {"yuki.managed_by": "other"}},
    ],
)
def test_gate_create_argv_rejects_untrusted_overrides(tmp_path, monkeypatch, changes):
    docker, workspace, private, labels = _inputs(tmp_path)
    monkeypatch.setattr("core.sandbox_runtime.os.getuid", lambda: 1000)
    monkeypatch.setattr("core.sandbox_runtime.os.getgid", lambda: 1000)
    values = {
        "docker_binary": str(docker),
        "policy": SandboxPolicy().validate(),
        "image": IMAGE,
        "workspace": str(workspace),
        "gate_arguments": ("--task", "task-1"),
        "private_gate_directory": str(private),
        "container_name": CONTAINER,
        "apparmor_profile": "docker-default",
        "container_labels": labels,
    }
    values.update(changes)
    with pytest.raises(ValueError):
        build_gate_container_create_argv(**values)


def test_gate_create_argv_rejects_symlinked_private_directory(tmp_path, monkeypatch):
    docker, workspace, private, labels = _inputs(tmp_path)
    link = tmp_path / "private-link"
    link.symlink_to(private, target_is_directory=True)
    monkeypatch.setattr("core.sandbox_runtime.os.getuid", lambda: 1000)
    monkeypatch.setattr("core.sandbox_runtime.os.getgid", lambda: 1000)
    with pytest.raises(ValueError, match="non-symlink"):
        build_gate_container_create_argv(
            docker_binary=str(docker),
            policy=SandboxPolicy().validate(),
            image=IMAGE,
            workspace=str(workspace),
            gate_arguments=("--task", "task-1"),
            private_gate_directory=str(link),
            container_name=CONTAINER,
            apparmor_profile="docker-default",
            container_labels=labels,
        )
