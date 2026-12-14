from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from core.execution_gate_docker_lifecycle import (
    CreatedGateContainer,
    DockerGateContainerClient,
    ExecutionGateDockerLifecycleError,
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
    binary.write_text("#!/bin/sh\\nexit 0\\n", encoding="utf-8")
    binary.chmod(0o700)
    return DockerGateContainerClient(
        docker_binary=str(binary),
        docker_host="unix:///tmp/docker.sock",
        runner=runner,
    )


def _inspect_payload(*, image=IMAGE, labels=LABELS):
    return [{
        "Id": CONTAINER.container_id,
        "Name": "/" + CONTAINER.name,
        "Config": {"Image": image, "Labels": labels},
        "State": {"Running": False, "Status": "created"},
    }]


def test_start_inspects_daemon_identity_before_start_command(tmp_path):
    calls = []

    def runner(argv, **kwargs):
        calls.append(argv)
        if argv[1] == "inspect":
            return SimpleNamespace(
                returncode=0,
                stdout=json.dumps(_inspect_payload()).encode(),
                stderr=b"",
            )
        return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

    client = _client(tmp_path, runner)
    client.start(
        container=CONTAINER,
        expected_image=IMAGE,
        expected_labels=LABELS,
    )

    assert calls == [
        [client.docker_binary, "inspect", "--type", "container", CONTAINER.container_id],
        [client.docker_binary, "start", CONTAINER.container_id],
    ]


def test_start_never_launches_container_when_daemon_identity_mismatches(tmp_path):
    calls = []

    def runner(argv, **kwargs):
        calls.append(argv)
        return SimpleNamespace(
            returncode=0,
            stdout=json.dumps(_inspect_payload(image="attacker/image:latest")).encode(),
            stderr=b"",
        )

    client = _client(tmp_path, runner)
    removed = []
    client.remove_container = lambda **kwargs: removed.append(kwargs) or True

    with pytest.raises(ExecutionGateDockerLifecycleError, match="identity verification"):
        client.start(
            container=CONTAINER,
            expected_image=IMAGE,
            expected_labels=LABELS,
        )

    assert len(calls) == 1
    assert calls[0][1] == "inspect"
    assert removed == [{"container_id": CONTAINER.container_id}]


def test_remove_container_uses_full_daemon_id_and_verifies_absence(tmp_path):
    calls = []

    def runner(argv, **kwargs):
        calls.append(argv)
        if argv[1] == "rm":
            return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")
        if argv[1] == "inspect":
            return SimpleNamespace(
                returncode=1,
                stdout=b"",
                stderr=("Error: no such container: " + CONTAINER.container_id).encode(),
            )
        raise AssertionError("unexpected Docker command")

    client = _client(tmp_path, runner)
    assert client.remove_container(container_id=CONTAINER.container_id) is True
    assert calls == [
        [client.docker_binary, "rm", "-f", CONTAINER.container_id],
        [client.docker_binary, "inspect", "--type", "container", CONTAINER.container_id],
    ]
