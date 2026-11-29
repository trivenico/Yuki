from types import SimpleNamespace
import sys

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
    with pytest.raises(ExecutionGateDockerLifecycleError, match="bind the requested identity"):
        docker.create(
            argv=[docker.docker_binary, "create", "--name", "yuki-" + "c" * 32, "image"],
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
        docker.remove(container=CreatedGateContainer("yuki-" + "b" * 32, "c" * 64))
    assert seen[0][-3:] == ["rm", "-f", "c" * 64]
    assert seen[1][-4:] == ["--filter", "id=" + "c" * 64, "--format", "{{.ID}}"]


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

    assert docker.remove(container=CreatedGateContainer(name, "c" * 64)) is True
    assert docker.remove(container=CreatedGateContainer(name, "c" * 64)) is True
    assert seen == [
        [docker.docker_binary, "rm", "-f", "c" * 64],
        [docker.docker_binary, "ps", "-a", "--no-trunc", "--filter", "id=" + "c" * 64, "--format", "{{.ID}}"],
    ]

def _inspect_payload(container, *, pid=4321, running=True, labels=None, image="gate@sha256:" + "a" * 64):
    import json
    return json.dumps({
        "Id": container.container_id,
        "Name": "/" + container.name,
        "State": {"Running": running, "Pid": pid},
        "Config": {
            "Image": image,
            "Labels": labels or {"yuki.task_id": "task-1", "yuki.worker_id": "worker-1"},
        },
    }).encode()


def test_inspect_running_identity_binds_exact_container_pid_image_and_labels(tmp_path):
    container = CreatedGateContainer("yuki-" + "b" * 32, "c" * 64)
    seen = []
    def runner(argv, **kwargs):
        seen.append(argv)
        return SimpleNamespace(returncode=0, stdout=_inspect_payload(container), stderr=b"")
    docker = client(tmp_path, runner)
    identity = docker.inspect_running_identity(
        container,
        expected_labels={"yuki.task_id": "task-1", "yuki.worker_id": "worker-1"},
        expected_image="gate@sha256:" + "a" * 64,
    )
    assert identity.container_id == container.container_id
    assert identity.name == "/" + container.name
    assert identity.host_pid == 4321
    assert identity.image == "gate@sha256:" + "a" * 64
    assert dict(identity.labels)["yuki.task_id"] == "task-1"
    assert seen[0][:3] == [docker.docker_binary, "inspect", "--format"]
    assert seen[0][-1] == container.container_id
    assert '"State":{"Running":' in seen[0][3]
    assert '"Labels":' in seen[0][3]


@pytest.mark.parametrize("payload", [
    lambda c: _inspect_payload(c, pid=0),
    lambda c: _inspect_payload(c, running=False),
    lambda c: _inspect_payload(c, labels={"yuki.task_id": "other", "yuki.worker_id": "worker-1"}),
    lambda c: _inspect_payload(c, image="other-image"),
    lambda c: b'{"Id":"' + (b"c" * 64) + b'","Id":"' + (b"d" * 64) + b'"}',
])
def test_inspect_running_identity_rejects_untrusted_or_mismatched_response(tmp_path, payload):
    container = CreatedGateContainer("yuki-" + "b" * 32, "c" * 64)
    docker = client(tmp_path, lambda *args, **kwargs: SimpleNamespace(
        returncode=0, stdout=payload(container), stderr=b"",
    ))
    with pytest.raises(ExecutionGateDockerLifecycleError):
        docker.inspect_running_identity(
            container,
            expected_labels={"yuki.task_id": "task-1", "yuki.worker_id": "worker-1"},
            expected_image="gate@sha256:" + "a" * 64,
        )


def test_inspect_running_identity_rejects_oversized_response(tmp_path):
    container = CreatedGateContainer("yuki-" + "b" * 32, "c" * 64)
    docker = client(tmp_path, lambda *args, **kwargs: SimpleNamespace(
        returncode=0, stdout=b"x" * 262145, stderr=b"",
    ))
    with pytest.raises(ExecutionGateDockerLifecycleError, match="size limit"):
        docker.inspect_running_identity(
            container, expected_labels={}, expected_image="gate@sha256:" + "a" * 64,
        )


def test_inspect_running_identity_rejects_mutable_image_reference(tmp_path):
    container = CreatedGateContainer("yuki-" + "b" * 32, "c" * 64)
    docker = client(tmp_path, lambda *args, **kwargs: SimpleNamespace(
        returncode=0, stdout=_inspect_payload(container), stderr=b"",
    ))
    with pytest.raises(ValueError, match="SHA-256 digest"):
        docker.inspect_running_identity(
            container,
            expected_labels={"yuki.task_id": "task-1", "yuki.worker_id": "worker-1"},
            expected_image="gate:latest",
        )


def test_remove_verifies_absence_by_full_immutable_id(tmp_path):
    seen = []
    def runner(argv, **kwargs):
        seen.append(argv)
        if argv[1] == "rm":
            return SimpleNamespace(returncode=1, stdout=b"", stderr=b"already removed")
        return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")
    docker = client(tmp_path, runner)
    container = CreatedGateContainer("yuki-" + "e" * 32, "f" * 64)
    assert docker.remove(container=container) is True
    assert docker.remove(container=container) is True
    assert seen == [
        [docker.docker_binary, "rm", "-f", "f" * 64],
        [docker.docker_binary, "ps", "-a", "--no-trunc", "--filter", "id=" + "f" * 64, "--format", "{{.ID}}"],
    ]


def test_remove_rejects_container_still_present_after_failed_rm(tmp_path):
    def runner(argv, **kwargs):
        if argv[1] == "rm":
            return SimpleNamespace(returncode=1, stdout=b"", stderr=b"busy")
        return SimpleNamespace(returncode=0, stdout=("f" * 64).encode(), stderr=b"")
    docker = client(tmp_path, runner)
    container = CreatedGateContainer("yuki-" + "e" * 32, "f" * 64)
    with pytest.raises(ExecutionGateDockerLifecycleError, match="still exists"):
        docker.remove(container=container)


def test_remove_rejects_container_still_present_even_when_rm_returns_zero(tmp_path):
    calls = []
    def runner(argv, **kwargs):
        calls.append(argv)
        if argv[1] == "rm":
            return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")
        return SimpleNamespace(returncode=0, stdout=("f" * 64).encode(), stderr=b"")
    docker = client(tmp_path, runner)
    container = CreatedGateContainer("yuki-" + "e" * 32, "f" * 64)
    with pytest.raises(ExecutionGateDockerLifecycleError, match="still exists"):
        docker.remove(container=container)
    assert len(calls) == 2


@pytest.mark.skipif(sys.platform != "linux", reason="Linux pipe selectors are required")
def test_default_subprocess_path_captures_small_output_with_bounded_pipes(tmp_path):
    binary = tmp_path / "docker-test"
    binary.write_text(
        "#!" + sys.executable + "\nimport os; os.write(1, b'ok')\n",
        encoding="utf-8",
    )
    binary.chmod(0o700)
    docker = DockerGateContainerClient(
        docker_binary=str(binary), docker_host="unix:///run/docker.sock",
    )
    result = docker._run([str(binary)])
    assert result.returncode == 0
    assert result.stdout == b"ok"
    assert result.stderr == b""


@pytest.mark.skipif(sys.platform != "linux", reason="Linux pipe selectors are required")
def test_default_subprocess_path_kills_command_that_exceeds_output_ceiling(tmp_path):
    import sys
    binary = tmp_path / "docker-test"
    binary.write_text(
        "#!" + sys.executable + "\nimport os; os.write(1, b'x' * 300000)\n",
        encoding="utf-8",
    )
    binary.chmod(0o700)
    docker = DockerGateContainerClient(
        docker_binary=str(binary), docker_host="unix:///run/docker.sock",
    )
    with pytest.raises(ExecutionGateDockerLifecycleError, match="output exceeds size limit"):
        docker._run([str(binary)])


@pytest.mark.skipif(sys.platform != "linux", reason="Linux pipe selectors are required")
def test_default_subprocess_path_kills_descendant_holding_pipe_after_parent_exit(tmp_path):
    import sys
    binary = tmp_path / "docker-test"
    binary.write_text(
        "#!" + sys.executable + "\n"
        "import subprocess,sys\n"
        "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n",
        encoding="utf-8",
    )
    binary.chmod(0o700)
    docker = DockerGateContainerClient(
        docker_binary=str(binary), docker_host="unix:///run/docker.sock",
        operation_timeout_seconds=0.2,
    )
    with pytest.raises(ExecutionGateDockerLifecycleError, match="timed out"):
        docker._run([str(binary)])
