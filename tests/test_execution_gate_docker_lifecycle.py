from __future__ import annotations

import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

from core.execution_gate_docker_lifecycle import (
    CreatedGateContainer,
    DockerGateContainerClient,
    ExecutionGateDockerLifecycleError,
)


def _client(tmp_path, runner):
    binary = tmp_path / "docker"
    binary.write_text("docker", encoding="utf-8")
    return DockerGateContainerClient(
        docker_binary=str(binary),
        docker_host="unix:///tmp/docker.sock",
        runner=runner,
    )


def test_created_container_requires_strict_name_and_id():
    valid = CreatedGateContainer("yuki-" + "a" * 32, "b" * 64)
    assert valid.container_id == "b" * 64
    with pytest.raises(ValueError):
        CreatedGateContainer("not-a-yuki-container", "b" * 64)
    with pytest.raises(ValueError):
        CreatedGateContainer("yuki-" + "a" * 32, "not-an-id")


def test_create_validates_name_and_daemon_identity(tmp_path):
    calls = []
    def runner(argv, **kwargs):
        calls.append(argv)
        return SimpleNamespace(returncode=0, stdout=("c" * 64 + "\n").encode(), stderr=b"")

    client = _client(tmp_path, runner)
    name = "yuki-" + "a" * 32
    created = client.create(
        argv=[client.docker_binary, "create", "--name", name, "image@sha256:" + "d" * 64],
        container_name=name,
    )
    assert created == CreatedGateContainer(name, "c" * 64)
    assert calls[0][0] == client.docker_binary


@pytest.mark.parametrize(
    "argv,name",
    [
        (["docker", "create", "--name", "yuki-" + "a" * 32, "image"], "yuki-" + "a" * 32),
        (["/docker", "run", "--name", "yuki-" + "a" * 32, "image"], "yuki-" + "a" * 32),
        (["/docker", "create", "--name", "yuki-" + "b" * 32, "image"], "yuki-" + "a" * 32),
    ],
)
def test_create_rejects_untrusted_argv(tmp_path, argv, name):
    client = _client(tmp_path, lambda *args, **kwargs: SimpleNamespace(returncode=0, stdout=b"d" * 64))
    argv[0] = client.docker_binary
    with pytest.raises(ValueError):
        client.create(argv=argv, container_name=name)


def test_create_rejects_malformed_daemon_container_id(tmp_path):
    client = _client(
        tmp_path,
        lambda *args, **kwargs: SimpleNamespace(returncode=0, stdout=b"short"),
    )
    name = "yuki-" + "a" * 32
    with pytest.raises(ExecutionGateDockerLifecycleError):
        client.create(
            argv=[client.docker_binary, "create", "--name", name, "image"],
            container_name=name,
        )


def test_start_uses_immutable_container_id(tmp_path):
    calls = []
    client = _client(
        tmp_path,
        lambda argv, **kwargs: (calls.append(argv) or SimpleNamespace(returncode=0, stdout=b"", stderr=b"")),
    )
    container = CreatedGateContainer("yuki-" + "a" * 32, "e" * 64)
    client.start(container)
    assert calls == [[client.docker_binary, "start", "e" * 64]]


def test_remove_requires_immutable_container_id_and_reports_daemon_failure(tmp_path):
    client = _client(
        tmp_path,
        lambda *args, **kwargs: SimpleNamespace(returncode=1, stdout=b"", stderr=b"permission denied"),
    )
    assert client.remove(container_id="b" * 64) is False
    with pytest.raises(ValueError):
        client.remove(container_id="unsafe;id")


def test_remove_targets_exact_immutable_container_id(tmp_path):
    calls = []
    client = _client(
        tmp_path,
        lambda argv, **kwargs: (
            calls.append(argv)
            or SimpleNamespace(returncode=0, stdout=b"", stderr=b"")
        ),
    )
    container_id = "b" * 64
    assert client.remove(container_id=container_id) is True
    assert calls == [[client.docker_binary, "rm", "-f", container_id]]


def test_remove_treats_missing_container_as_already_removed(tmp_path):
    client = _client(
        tmp_path,
        lambda *args, **kwargs: SimpleNamespace(returncode=1, stdout=b"", stderr=b"Error: No such container"),
    )
    assert client.remove(container_id="b" * 64) is True


def test_docker_client_requires_local_unix_socket(tmp_path):
    binary = tmp_path / "docker"
    binary.write_text("docker", encoding="utf-8")
    with pytest.raises(ValueError):
        DockerGateContainerClient(
            docker_binary=str(binary),
            docker_host="tcp://127.0.0.1:2375",
        )


def test_inspect_state_returns_only_validated_exact_container_state(tmp_path):
    container_id = "f" * 64
    calls = []

    def runner(argv, **kwargs):
        calls.append(argv)
        payload = [{
            "Id": container_id,
            "State": {"Running": False, "OOMKilled": False, "ExitCode": 0},
            "Config": {"Env": ["SECRET=value"]},
        }]
        return SimpleNamespace(
            returncode=0, stdout=(container_id + " " + __import__("json").dumps(payload[0]["State"])).encode(),
            stderr=b"",
        )

    client = _client(tmp_path, runner)
    state = client.inspect_state(container_id=container_id)
    assert state == {"running": False, "oom_killed": False, "exit_code": 0}
    assert calls == [[client.docker_binary, "inspect", "--format", "{{.Id}} {{json .State}}", container_id]]


@pytest.mark.parametrize(
    "container_id,payload",
    [
        ("invalid", []),
        ("f" * 64, [{"Id": "e" * 64, "State": {"Running": False, "OOMKilled": False, "ExitCode": 0}}]),
        ("f" * 64, [{"Id": "f" * 64, "State": {"Running": "false", "OOMKilled": False, "ExitCode": 0}}]),
        ("f" * 64, [{"Id": "f" * 64, "State": {"Running": False, "OOMKilled": False, "ExitCode": True}}]),
        ("f" * 64, [{"Id": "f" * 64, "State": {"Running": False, "OOMKilled": True, "ExitCode": 0}}]),
    ],
)
def test_inspect_state_rejects_untrusted_identity_or_state(tmp_path, container_id, payload):
    calls = []

    def runner(argv, **kwargs):
        calls.append(argv)
        return SimpleNamespace(
            returncode=0, stdout=(payload[0]["Id"] + " " + __import__("json").dumps(payload[0]["State"])).encode(),
            stderr=b"",
        )

    client = _client(tmp_path, runner)
    with pytest.raises((ValueError, ExecutionGateDockerLifecycleError)):
        client.inspect_state(container_id=container_id)
    if container_id == "invalid":
        assert calls == []


@pytest.mark.skipif(os.name != "posix", reason="selector-based pipe test requires POSIX")
@pytest.mark.parametrize("exit_code,should_raise", [(0, False), (9, True)])
def test_follow_logs_checks_docker_client_exit_status(
    tmp_path, monkeypatch, exit_code, should_raise
):
    client = _client(tmp_path, lambda *args, **kwargs: None)
    real_popen = subprocess.Popen

    def fake_popen(*args, **kwargs):
        script = (
            "import sys; "
            "sys.stdout.buffer.write(b'workload-out'); "
            "sys.stderr.buffer.write(b'workload-err'); "
            f"sys.exit({exit_code})"
        )
        return real_popen(
            [sys.executable, "-c", script],
            stdin=kwargs["stdin"],
            stdout=kwargs["stdout"],
            stderr=kwargs["stderr"],
            env=kwargs["env"],
            bufsize=kwargs["bufsize"],
        )

    monkeypatch.setattr(
        "core.execution_gate_docker_lifecycle.subprocess.Popen", fake_popen
    )
    if should_raise:
        with pytest.raises(ExecutionGateDockerLifecycleError):
            client.follow_logs(
                container_id="a" * 64,
                output_limit_bytes=1024,
                should_stop=lambda: False,
                poll_interval_seconds=0.01,
            )
    else:
        result = client.follow_logs(
            container_id="a" * 64,
            output_limit_bytes=1024,
            should_stop=lambda: False,
            poll_interval_seconds=0.01,
        )
        assert result == (b"workload-out", b"workload-err", False, None)


@pytest.mark.parametrize("stdout,returncode", [(b"{malformed", 0), (b"x" * 65_537, 0), (b"", 1)])
def test_inspect_state_rejects_malformed_oversized_or_failed_docker_output(
    tmp_path, stdout, returncode
):
    client = _client(
        tmp_path,
        lambda *args, **kwargs: SimpleNamespace(
            returncode=returncode, stdout=stdout, stderr=b""
        ),
    )
    with pytest.raises(ExecutionGateDockerLifecycleError):
        client.inspect_state(container_id="f" * 64)


@pytest.mark.skipif(os.name != "posix", reason="executable-script test requires POSIX")
def test_real_docker_subprocess_output_is_bounded_before_capture(tmp_path):
    binary = tmp_path / "docker"
    binary.write_text(
        "#!/usr/bin/env python3\\n"
        "import sys\\n"
        "sys.stdout.write('x' * 2000000)\\n",
        encoding="utf-8",
    )
    binary.chmod(0o755)
    client = DockerGateContainerClient(
        docker_binary=str(binary),
        docker_host="unix:///tmp/docker.sock",
        command_timeout_seconds=2,
    )
    with pytest.raises(ExecutionGateDockerLifecycleError, match="oversized output"):
        client.inspect_state(container_id="f" * 64)


@pytest.mark.skipif(os.name != "posix", reason="executable-script test requires POSIX")
def test_real_docker_subprocess_combines_stdout_and_stderr_budget(tmp_path):
    binary = tmp_path / "docker"
    binary.write_text(
        "#!/usr/bin/env python3\\n"
        "import sys\\n"
        "sys.stdout.buffer.write(b'o' * 40000)\\n"
        "sys.stderr.buffer.write(b'e' * 40000)\\n",
        encoding="utf-8",
    )
    binary.chmod(0o755)
    client = DockerGateContainerClient(
        docker_binary=str(binary),
        docker_host="unix:///tmp/docker.sock",
        command_timeout_seconds=2,
    )
    with pytest.raises(ExecutionGateDockerLifecycleError, match="oversized output"):
        client.inspect_state(container_id="f" * 64)
