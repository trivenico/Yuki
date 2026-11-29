from types import SimpleNamespace

import pytest

from core.execution_gate_docker_lifecycle import (
    CreatedGateContainer,
    DockerGateContainerClient,
    ExecutionGateDockerLifecycleError,
)


def client(tmp_path, runner):
    binary = tmp_path / "docker"
    binary.write_text("", encoding="utf-8")
    return DockerGateContainerClient(
        docker_binary=str(binary), docker_host="unix:///run/docker.sock", runner=runner,
    )


def test_created_container_requires_full_identity():
    with pytest.raises(ValueError):
        CreatedGateContainer("yuki-" + "a" * 32, "short")
    with pytest.raises(ValueError):
        CreatedGateContainer("other-name", "a" * 64)


def test_client_rejects_remote_daemon_and_relative_binary():
    with pytest.raises(ValueError, match="absolute"):
        DockerGateContainerClient(docker_binary="docker", docker_host="unix:///run/docker.sock")
    with pytest.raises(ValueError, match="local Unix"):
        DockerGateContainerClient(docker_binary="/usr/bin/docker", docker_host="tcp://daemon:2375")


def test_create_validates_argv_and_exact_daemon_identity(tmp_path):
    seen = []
    def runner(argv, **kwargs):
        seen.append((argv, kwargs))
        return SimpleNamespace(returncode=0, stdout=("c" * 64).encode(), stderr=b"")
    docker = client(tmp_path, runner)
    name = "yuki-" + "b" * 32
    result = docker.create(
        argv=[docker.docker_binary, "create", "--name", name, "image"],
        container_name=name,
    )
    assert result == CreatedGateContainer(name, "c" * 64)
    assert seen[0][1]["env"]["DOCKER_HOST"] == "unix:///run/docker.sock"
    assert "shell" not in seen[0][1]


def test_create_rejects_unbound_or_malformed_identity(tmp_path):
    docker = client(tmp_path, lambda *args, **kwargs: SimpleNamespace(
        returncode=0, stdout=b"not-a-container-id", stderr=b"",
    ))
    name = "yuki-" + "b" * 32
    with pytest.raises(ExecutionGateDockerLifecycleError, match="binds"):
        docker.create(
            argv=[docker.docker_binary, "create", "image"],
            container_name=name,
        )
    with pytest.raises(ExecutionGateDockerLifecycleError, match="invalid container identity"):
        docker.create(
            argv=[docker.docker_binary, "create", "--name", name, "image"],
            container_name=name,
        )


def test_start_uses_exact_container_id(tmp_path):
    seen = []
    docker = client(tmp_path, lambda argv, **kwargs: (
        seen.append(argv) or SimpleNamespace(returncode=0, stdout=b"", stderr=b"")
    ))
    container = CreatedGateContainer("yuki-" + "b" * 32, "c" * 64)
    docker.start(container)
    assert seen == [[docker.docker_binary, "start", "c" * 64]]


def test_remove_fails_closed_when_daemon_cannot_verify_absence(tmp_path):
    seen = []
    def runner(argv, **kwargs):
        seen.append(argv)
        return SimpleNamespace(returncode=1, stdout=b"", stderr=b"daemon unavailable")
    docker = client(tmp_path, runner)
    with pytest.raises(ExecutionGateDockerLifecycleError, match="verify"):
        docker.remove(container_name="yuki-" + "b" * 32)
    assert seen[0][-3:] == ["rm", "-f", "yuki-" + "b" * 32]
    assert seen[1][-2:] == ["inspect", "yuki-" + "b" * 32]


def test_runner_exception_is_sanitized(tmp_path):
    def runner(*args, **kwargs):
        raise RuntimeError("secret socket details")
    docker = client(tmp_path, runner)
    with pytest.raises(ExecutionGateDockerLifecycleError, match="operation failed") as exc:
        docker._run([docker.docker_binary, "version"])
    assert "secret socket details" not in str(exc.value)


def test_log_output_limit_is_validated(tmp_path):
    docker = client(tmp_path, lambda *args, **kwargs: None)
    with pytest.raises(ExecutionGateDockerLifecycleError, match="output limit"):
        docker.follow_logs(
            container_id="c" * 64, output_limit_bytes=65_537, should_stop=lambda: False,
        )

def test_confirmed_removal_is_idempotent_for_monitor_and_executor(tmp_path):
    seen = []

    def runner(argv, **kwargs):
        seen.append(argv)
        return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

    docker = client(tmp_path, runner)
    name = "yuki-" + "d" * 32

    assert docker.remove(container_name=name) is True
    assert docker.remove(container_name=name) is True
    assert seen == [[docker.docker_binary, "rm", "-f", name]]

