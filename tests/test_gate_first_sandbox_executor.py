from __future__ import annotations

import json
import hashlib
from types import SimpleNamespace

import pytest

from automation.agent_execution_spec import AgentExecutionSpec, ExecutionBudget
from core.execution_gate_docker_lifecycle import CreatedGateContainer, DockerGateContainerClient
from core.execution_gate_session import ExecutionGateAuthorizationSession
from core.gate_first_post_exec_monitor import DockerGatePostExecMonitor
from core.gate_first_sandbox_executor import GateFirstDockerSandboxExecutor, GateFirstExecutionError
from core.sandbox_executor import SandboxExecutionProfile
from core.sandbox_policy import SandboxPolicy


def _spec_digest(spec):
    return hashlib.sha256(json.dumps(
        spec.to_dict(), ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False,
    ).encode("utf-8")).hexdigest()


def _docker_client(tmp_path, runner=None):
    binary = tmp_path / "docker"
    binary.write_text("#!/bin/sh\\nexit 0\\n", encoding="utf-8")
    binary.chmod(0o700)
    return DockerGateContainerClient(
        docker_binary=str(binary),
        docker_host="unix:///tmp/docker.sock",
        runner=runner or (lambda *args, **kwargs: None),
    )


def _host_preflight(tmp_path):
    return lambda: {
        "platform": "linux",
        "user_namespace_mapping_verified": True,
        "release_publisher_ownership_verified": True,
        "trusted_observer_configuration_verified": True,
        "host_procfs_visibility_verified": True,
        "host_capabilities_verified": True,
        "trusted_identity_callbacks": True,
        "trusted_supervisor_collector": True,
        "trusted_evidence_builder": True,
        "service_uid": 1000,
        "docker_binary": str((tmp_path / "docker").resolve()),
        "docker_socket": "/tmp/docker.sock",
    }


def test_gate_first_executor_uses_builtin_post_exec_monitor(tmp_path):
    private_root = tmp_path / "private"
    private_root.mkdir(mode=0o700)
    private_root.chmod(0o700)
    client = _docker_client(tmp_path)
    executor = GateFirstDockerSandboxExecutor(
        docker_client=client,
        docker_binary=str(tmp_path / "docker"),
        apparmor_profile="docker-default",
        private_directory_root=str(private_root),
        expected_gate_host_uid=1000,
        uid_resolver=lambda pid: 1000,
        exec_observer=lambda *args, **kwargs: True,
        supervisor_collector_factory=lambda **kwargs: None,
    )
    assert isinstance(executor.post_exec_monitor, DockerGatePostExecMonitor)


def test_gate_first_executor_rejects_mutated_spec_with_reused_id_before_docker(tmp_path):
    private_root = tmp_path / "private"
    private_root.mkdir(mode=0o700)
    private_root.chmod(0o700)
    executor = GateFirstDockerSandboxExecutor(
        docker_client=_docker_client(tmp_path),
        docker_binary=str(tmp_path / "docker"),
        apparmor_profile="docker-default",
        private_directory_root=str(private_root),
        expected_gate_host_uid=1000,
        uid_resolver=lambda pid: 1000,
        exec_observer=lambda *args, **kwargs: True,
        supervisor_collector_factory=lambda **kwargs: None,
    )
    registered = AgentExecutionSpec(
        spec_id="spec-1", role="coder", instructions="Approved instructions",
        capabilities=("sandbox.execute",),
    )
    tampered = AgentExecutionSpec(
        spec_id="spec-1", role="coder", instructions="Changed instructions",
        capabilities=("sandbox.execute",),
    )
    task = SimpleNamespace(
        run_id="task-1", owner_id="owner-1", state="running", lease_expires_at="2999-01-01T00:00:00+00:00",
        lease_owner="worker-1", agent_execution_spec_id="spec-1",
        agent_execution_spec_sha256=_spec_digest(registered),
    )
    profile = SandboxExecutionProfile(
        spec_id="spec-1", image="python@sha256:" + "a" * 64,
        policy=SandboxPolicy().validate(), command=("python", "-V"),
        workspace_resolver=lambda task: "/workspace",
    )
    with pytest.raises(GateFirstExecutionError, match="immutable execution specification"):
        executor.execute(task=task, worker_id="worker-1", execution_spec=tampered, profile=profile)
    assert list(private_root.iterdir()) == []
def test_gate_first_executor_rejects_invalid_lease_before_docker(tmp_path):
    private_root = tmp_path / "private"
    private_root.mkdir(mode=0o700)
    private_root.chmod(0o700)
    executor = GateFirstDockerSandboxExecutor(
        docker_client=_docker_client(tmp_path),
        docker_binary=str(tmp_path / "docker"),
        apparmor_profile="docker-default",
        private_directory_root=str(private_root),
        expected_gate_host_uid=1000,
        uid_resolver=lambda pid: 1000,
        exec_observer=lambda *args, **kwargs: True,
        supervisor_collector_factory=lambda **kwargs: None,
    )
    with pytest.raises(GateFirstExecutionError, match="lease"):
        executor.execute(
            task=object(),
            worker_id="worker-1",
            execution_spec=None,
            profile=None,
        )
    assert list(private_root.iterdir()) == []



@pytest.mark.parametrize("error_type", [RuntimeError, KeyboardInterrupt])
def test_executor_records_terminal_failure_when_post_exec_monitor_raises(tmp_path, monkeypatch, error_type):
    private_root = tmp_path / "private"
    private_root.mkdir(mode=0o700)
    private_root.chmod(0o700)
    client = _docker_client(tmp_path)
    container = CreatedGateContainer("yuki-" + "b" * 32, "c" * 64)
    client.create = lambda **kwargs: container
    client.start = lambda **kwargs: None
    client.remove_container = lambda **kwargs: True

    session_arguments = []

    class FakeSession:
        private_gate_directory = "/private/gate"
        gate_arguments = ("--gate",)
        def __init__(self, **kwargs):
            session_arguments.append(kwargs)
        def open(self):
            return None
        def close(self):
            return None
        def bind_gate_identity(self, *args, **kwargs):
            return None
        def release(self, *args, **kwargs):
            return None

    monkeypatch.setattr(
        "core.gate_first_sandbox_executor.build_gate_container_create_argv",
        lambda **kwargs: ("docker", "create", "gate-only"),
    )
    executor = GateFirstDockerSandboxExecutor(
        docker_client=client,
        docker_binary=str(tmp_path / "docker"),
        apparmor_profile="docker-default",
        private_directory_root=str(private_root),
        expected_gate_host_uid=1000,
        uid_resolver=lambda pid: 1000,
        exec_observer=lambda *args, **kwargs: True,
        supervisor_collector_factory=lambda **kwargs: (
            lambda *args: {"verified": True}
        ),
        session_factory=FakeSession,
        host_preflight=_host_preflight(tmp_path),
        post_exec_monitor=lambda **kwargs: (_ for _ in ()).throw(error_type("monitor failed")),
    )
    spec = AgentExecutionSpec(
        spec_id="spec-1", role="reviewer", instructions="Run the approved task",
        capabilities=("sandbox.execute",),
        budget=ExecutionBudget(max_runtime_seconds=30, max_memory_mb=128),
    )
    profile = SandboxExecutionProfile(
        spec_id="spec-1", image="python@sha256:" + "a" * 64,
        policy=SandboxPolicy(timeout_seconds=30, memory_mb=128).validate(),
        command=("python", "-V"), workspace_resolver=lambda task: "/workspace",
    )
    task = SimpleNamespace(
        run_id="task-1", owner_id="owner-1", state="running", lease_expires_at="2999-01-01T00:00:00+00:00",
        lease_owner="worker-1", agent_execution_spec_id="spec-1",
        agent_execution_spec_sha256=_spec_digest(spec),
    )
    events = []
    with pytest.raises(error_type, match="monitor failed"):
        executor.execute(
            task=task, worker_id="worker-1", execution_spec=spec,
            profile=profile,
            lifecycle_callback=lambda kind, container_id, result: events.append(
                (kind, container_id, result)
            ),
        )
    assert [event[0] for event in events] == [
        "task.sandbox.started", "task.sandbox.failed",
    ]
    assert events[0][1] == events[1][1] == container.container_id
    assert events[1][2] is None
    assert session_arguments[0]["expected_command"] == profile.command
    assert list(private_root.iterdir()) == []

    # If the start journal write fails after the workload crosses the gate
    # release boundary, the executor must still attempt a terminal failure.
    start_write_events = []
    def fail_start_journal(kind, container_id, result):
        start_write_events.append((kind, container_id, result))
        if kind == "task.sandbox.started":
            raise RuntimeError("start journal unavailable")

    with pytest.raises(RuntimeError, match="start journal unavailable"):
        executor.execute(
            task=task, worker_id="worker-1", execution_spec=spec,
            profile=profile, lifecycle_callback=fail_start_journal,
        )
    assert [event[0] for event in start_write_events] == [
        "task.sandbox.started", "task.sandbox.failed",
    ]
    assert all(event[1] == container.container_id for event in start_write_events)
    assert list(private_root.iterdir()) == []

def test_post_exec_monitor_polls_exact_container_and_bounds_logs(tmp_path):
    calls = []
    def runner(argv, **kwargs):
        calls.append(argv)
        if "inspect" in argv:
            payload = [{"Id": "c" * 64, "State": {"Running": False, "ExitCode": 0, "OOMKilled": False}}]
            return SimpleNamespace(returncode=0, stdout=json.dumps(payload).encode(), stderr=b"")
        return SimpleNamespace(returncode=0, stdout=b"hello", stderr=b"error")

    client = _docker_client(tmp_path, runner)
    client.follow_logs = lambda **kwargs: (b"hello", b"err", False, None)
    monitor = DockerGatePostExecMonitor(docker_client=client, output_limit_bytes=8)
    policy = SandboxPolicy(max_output_bytes=8).validate()
    profile = SandboxExecutionProfile(
        spec_id="spec-1", image="python@sha256:" + "a" * 64,
        policy=policy, command=("python", "-V"), workspace_resolver=lambda task: "/tmp",
    )
    container = CreatedGateContainer("yuki-" + "b" * 32, "c" * 64)
    result = monitor(
        container=container, snapshot=object(), task=object(),
        execution_spec=object(), profile=profile, started_at=__import__("time").monotonic(),
    )
    assert result.container_id == "c" * 64
    assert result.exit_code == 0
    assert result.stdout == b"hello"
    assert result.stderr == b"err"
    assert result.output_truncated is False
    assert calls[0][-2:] == ["inspect", "c" * 64]


def test_post_exec_monitor_cancels_and_removes_container_by_daemon_id(tmp_path):
    calls = []
    client = _docker_client(tmp_path)
    client.remove_container = lambda *, container_id: calls.append(container_id) or True
    monitor = DockerGatePostExecMonitor(docker_client=client)
    profile = SandboxExecutionProfile(
        spec_id="spec-1", image="python@sha256:" + "a" * 64,
        policy=SandboxPolicy().validate(), command=("python", "-V"),
        workspace_resolver=lambda task: "/tmp",
    )
    container = CreatedGateContainer("yuki-" + "b" * 32, "c" * 64)
    result = monitor(
        container=container, snapshot=object(), task=object(),
        execution_spec=object(), profile=profile,
        started_at=__import__("time").monotonic(),
        cancellation_check=lambda: True,
    )
    assert result.cancelled is True
    assert result.exit_code == -1
    assert calls == [container.container_id]



def test_post_exec_monitor_bounds_completed_container_logs(tmp_path):
    calls = []
    def runner(argv, **kwargs):
        calls.append(argv)
        if "inspect" in argv:
            payload = [{"Id": "c" * 64, "State": {"Running": False, "ExitCode": 0, "OOMKilled": False}}]
            return SimpleNamespace(returncode=0, stdout=json.dumps(payload).encode(), stderr=b"")
        return SimpleNamespace(returncode=0, stdout=b"x" * 12, stderr=b"")

    client = _docker_client(tmp_path, runner)
    monitor = DockerGatePostExecMonitor(docker_client=client, output_limit_bytes=8)
    profile = SandboxExecutionProfile(
        spec_id="spec-1", image="python@sha256:" + "a" * 64,
        policy=SandboxPolicy(max_output_bytes=8).validate(),
        command=("python", "-V"), workspace_resolver=lambda task: "/tmp",
    )
    container = CreatedGateContainer("yuki-" + "b" * 32, "c" * 64)
    result = monitor(
        container=container, snapshot=object(), task=object(),
        execution_spec=object(), profile=profile,
        started_at=__import__("time").monotonic(),
    )
    assert result.output_truncated is True
    assert result.exit_code == 0
    assert result.stdout == b"x" * 8
    assert calls[0][-2:] == ["inspect", container.container_id]
    assert calls[1][-2:] == ["logs", container.container_id]


def test_post_exec_monitor_timeout_removes_by_daemon_id(tmp_path):
    calls = []
    client = _docker_client(tmp_path)
    client.remove_container = lambda *, container_id: calls.append(container_id) or True
    monitor = DockerGatePostExecMonitor(docker_client=client)
    profile = SandboxExecutionProfile(
        spec_id="spec-1", image="python@sha256:" + "a" * 64,
        policy=SandboxPolicy(timeout_seconds=1).validate(),
        command=("python", "-V"), workspace_resolver=lambda task: "/tmp",
    )
    container = CreatedGateContainer("yuki-" + "b" * 32, "c" * 64)
    result = monitor(
        container=container, snapshot=object(), task=object(),
        execution_spec=object(), profile=profile,
        started_at=__import__("time").monotonic() - 2,
    )
    assert result.timed_out is True
    assert calls == [container.container_id]

def test_gate_first_execution_requires_host_preflight_before_private_state_or_docker(tmp_path):
    private_root = tmp_path / "private"
    private_root.mkdir(mode=0o700)
    private_root.chmod(0o700)
    client = _docker_client(tmp_path)
    calls = []
    client.create = lambda **kwargs: calls.append("create")
    executor = GateFirstDockerSandboxExecutor(
        docker_client=client,
        docker_binary=str(tmp_path / "docker"),
        apparmor_profile="docker-default",
        private_directory_root=str(private_root),
        expected_gate_host_uid=1000,
        uid_resolver=lambda pid: 1000,
        exec_observer=lambda *args, **kwargs: True,
        supervisor_collector_factory=lambda **kwargs: None,
    )
    spec = AgentExecutionSpec(
        spec_id="spec-1", role="reviewer", instructions="Run approved task",
        capabilities=("sandbox.execute",),
        budget=ExecutionBudget(max_runtime_seconds=30, max_memory_mb=128),
    )
    profile = SandboxExecutionProfile(
        spec_id="spec-1", image="python@sha256:" + "a" * 64,
        policy=SandboxPolicy(timeout_seconds=30, memory_mb=128).validate(),
        command=("python", "-V"), workspace_resolver=lambda task: "/workspace",
    )
    task = SimpleNamespace(
        run_id="task-1", owner_id="owner-1", state="running", lease_expires_at="2999-01-01T00:00:00+00:00",
        lease_owner="worker-1", agent_execution_spec_id="spec-1",
        agent_execution_spec_sha256=_spec_digest(spec),
    )
    with pytest.raises(GateFirstExecutionError, match="operator-owned host preflight"):
        executor.execute(task=task, worker_id="worker-1", execution_spec=spec, profile=profile)
    assert calls == []
    assert list(private_root.iterdir()) == []


def test_gate_first_execution_rejects_incomplete_host_preflight(tmp_path):
    private_root = tmp_path / "private"
    private_root.mkdir(mode=0o700)
    private_root.chmod(0o700)
    executor = GateFirstDockerSandboxExecutor(
        docker_client=_docker_client(tmp_path),
        docker_binary=str(tmp_path / "docker"),
        apparmor_profile="docker-default",
        private_directory_root=str(private_root),
        expected_gate_host_uid=1000,
        uid_resolver=lambda pid: 1000,
        exec_observer=lambda *args, **kwargs: True,
        supervisor_collector_factory=lambda **kwargs: None,
        host_preflight=lambda: {"platform": "linux"},
    )
    spec = AgentExecutionSpec(
        spec_id="spec-1", role="reviewer", instructions="Run approved task",
        capabilities=("sandbox.execute",),
        budget=ExecutionBudget(max_runtime_seconds=30, max_memory_mb=128),
    )
    profile = SandboxExecutionProfile(
        spec_id="spec-1", image="python@sha256:" + "a" * 64,
        policy=SandboxPolicy(timeout_seconds=30, memory_mb=128).validate(),
        command=("python", "-V"), workspace_resolver=lambda task: "/workspace",
    )
    task = SimpleNamespace(
        run_id="task-1", owner_id="owner-1", state="running", lease_expires_at="2999-01-01T00:00:00+00:00",
        lease_owner="worker-1", agent_execution_spec_id="spec-1",
        agent_execution_spec_sha256=_spec_digest(spec),
    )
    with pytest.raises(GateFirstExecutionError, match="incomplete or untrusted"):
        executor.execute(task=task, worker_id="worker-1", execution_spec=spec, profile=profile)
    assert list(private_root.iterdir()) == []


def test_gate_first_execution_rejects_integer_one_as_boolean_preflight_evidence(tmp_path):
    private_root = tmp_path / "private"
    private_root.mkdir(mode=0o700)
    private_root.chmod(0o700)
    report = _host_preflight(tmp_path)()
    report["host_capabilities_verified"] = 1
    executor = GateFirstDockerSandboxExecutor(
        docker_client=_docker_client(tmp_path),
        docker_binary=str(tmp_path / "docker"),
        apparmor_profile="docker-default",
        private_directory_root=str(private_root),
        expected_gate_host_uid=1000,
        uid_resolver=lambda pid: 1000,
        exec_observer=lambda *args, **kwargs: True,
        supervisor_collector_factory=lambda **kwargs: None,
        host_preflight=lambda: report,
    )
    spec = AgentExecutionSpec(
        spec_id="spec-1", role="reviewer", instructions="Run approved task",
        capabilities=("sandbox.execute",),
        budget=ExecutionBudget(max_runtime_seconds=30, max_memory_mb=128),
    )
    profile = SandboxExecutionProfile(
        spec_id="spec-1", image="python@sha256:" + "a" * 64,
        policy=SandboxPolicy(timeout_seconds=30, memory_mb=128).validate(),
        command=("python", "-V"), workspace_resolver=lambda task: "/workspace",
    )
    task = SimpleNamespace(
        run_id="task-1", owner_id="owner-1", state="running", lease_expires_at="2999-01-01T00:00:00+00:00",
        lease_owner="worker-1", agent_execution_spec_id="spec-1",
        agent_execution_spec_sha256=_spec_digest(spec),
    )
    with pytest.raises(GateFirstExecutionError, match="incomplete or untrusted"):
        executor.execute(task=task, worker_id="worker-1", execution_spec=spec, profile=profile)
    assert list(private_root.iterdir()) == []
