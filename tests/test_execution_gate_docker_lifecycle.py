from __future__ import annotations

from types import SimpleNamespace

import pytest

from core.execution_gate_docker_lifecycle import (
    CreatedGateContainer,
    DockerGateContainerClient,
)


IMAGE = "python@sha256:" + "a" * 64
CONTAINER = CreatedGateContainer("yuki-" + "b" * 32, "c" * 64)
LABELS = {
    "yuki.managed_by": "yuki",
    "yuki.task_id": "task-1",
    "yuki.worker_id": "worker-1",
    "yuki.owner_sha256": "d" * 64,
    "yuki.profile_id": "profile-1",
    "yuki.image_digest": "sha256:" + "a" * 64,
}


def _client(tmp_path, runner):
    binary = tmp_path / "docker"
    binary.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    binary.chmod(0o700)
    return DockerGateContainerClient(
        docker_binary=str(binary),
        docker_host="unix:///tmp/docker.sock",
        runner=runner,
    )


def test_start_verifies_daemon_identity_before_start_command(tmp_path):
    calls = []
    verified = []

    def runner(argv, **kwargs):
        calls.append(argv)
        return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

    client = _client(tmp_path, runner)
    client.verify_created_container = lambda **kwargs: verified.append(kwargs)

    client.start(
        container=CONTAINER,
        expected_image=IMAGE,
        expected_labels=LABELS,
    )

    assert verified == [{
        "container": CONTAINER,
        "expected_image": IMAGE,
        "expected_labels": LABELS,
    }]
    assert calls == [[client.docker_binary, "start", CONTAINER.container_id]]


def test_start_never_launches_container_when_verification_fails(tmp_path):
    calls = []

    def runner(argv, **kwargs):
        calls.append(argv)
        return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

    client = _client(tmp_path, runner)

    def reject(**kwargs):
        raise ValueError("daemon identity mismatch")

    client.verify_created_container = reject
    with pytest.raises(ValueError, match="identity mismatch"):
        client.start(
            container=CONTAINER,
            expected_image=IMAGE,
            expected_labels=LABELS,
        )
    assert calls == []
