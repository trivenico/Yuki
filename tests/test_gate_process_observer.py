from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from evaluation.gate_process_observer import observe_gate_process_identity


class FakeProcess:
    pid = 321
    start_time_ticks = 987654

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None

    def verify(self):
        return True


class FakeCgroup:
    def __init__(self):
        self.descriptor = 55

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None

    def fileno(self):
        return self.descriptor


def test_observer_composes_pinned_process_cgroup_and_namespace_sources():
    isolation = SimpleNamespace(uid=(1000, 1000, 1000, 1000), gid=(1001, 1001, 1001, 1001))
    membership = SimpleNamespace(verified=True, process_start_time=987654)
    with (
        patch("evaluation.gate_process_observer.PinnedLinuxProcess.open", return_value=FakeProcess()),
        patch("evaluation.gate_process_observer.inspect_linux_process_isolation", return_value=isolation),
        patch("evaluation.gate_process_observer.verify_process_cgroup_membership_pinned", return_value=membership),
        patch("evaluation.gate_process_observer.open_pinned_cgroup_directory", side_effect=lambda *_: FakeCgroup()),
        patch("evaluation.gate_process_observer.pinned_cgroup_contains_pid", return_value=True),
        patch("evaluation.gate_process_observer.os.fstat", return_value=SimpleNamespace(st_ino=7788)),
        patch("evaluation.gate_process_observer._read_pid_namespace_inode", return_value=8899),
    ):
        observed = observe_gate_process_identity(
            container_id="a" * 64,
            host_pid=321,
            expected_host_pid=321,
            expected_relative_cgroup_path="yuki/run-1",
            trusted_cgroup_mount_root_fd=44,
            expected_uid=1000,
            expected_gid=1001,
        )
    assert observed.pid == 321
    assert observed.pid_start_time_ticks == 987654
    assert observed.uid == 1000
    assert observed.gid == 1001
    assert observed.pid_namespace_inode == 8899
    assert observed.cgroup_inode == 7788


def test_observer_rejects_runtime_pid_mismatch_before_procfs_access():
    with pytest.raises(ProcessLookupError, match="runtime lifecycle PID"):
        observe_gate_process_identity(
            container_id="a" * 64,
            host_pid=321,
            expected_host_pid=322,
            expected_relative_cgroup_path="yuki/run-1",
            trusted_cgroup_mount_root_fd=44,
            expected_uid=1000,
            expected_gid=1001,
        )


def test_observer_rejects_uid_or_gid_mismatch():
    for isolation, uid, gid in (
        (SimpleNamespace(uid=(1000, 1002, 1000, 1000), gid=(1001,) * 4), 1000, 1001),
        (SimpleNamespace(uid=(1000,) * 4, gid=(1001, 1002, 1001, 1001)), 1000, 1001),
    ):
        with (
            patch("evaluation.gate_process_observer.PinnedLinuxProcess.open", return_value=FakeProcess()),
            patch("evaluation.gate_process_observer.inspect_linux_process_isolation", return_value=isolation),
        ):
            with pytest.raises(PermissionError):
                observe_gate_process_identity(
                    container_id="a" * 64,
                    host_pid=321,
                    expected_host_pid=321,
                    expected_relative_cgroup_path="yuki/run-1",
                    trusted_cgroup_mount_root_fd=44,
                    expected_uid=uid,
                    expected_gid=gid,
                )


def test_observer_rejects_unverified_or_mismatched_cgroup_identity():
    isolation = SimpleNamespace(uid=(1000,) * 4, gid=(1001,) * 4)
    for membership in (
        SimpleNamespace(verified=False, process_start_time=987654),
        SimpleNamespace(verified=True, process_start_time=987655),
    ):
        with (
            patch("evaluation.gate_process_observer.PinnedLinuxProcess.open", return_value=FakeProcess()),
            patch("evaluation.gate_process_observer.inspect_linux_process_isolation", return_value=isolation),
            patch("evaluation.gate_process_observer.verify_process_cgroup_membership_pinned", return_value=membership),
        ):
            with pytest.raises(ProcessLookupError, match="cgroup membership"):
                observe_gate_process_identity(
                    container_id="a" * 64,
                    host_pid=321,
                    expected_host_pid=321,
                    expected_relative_cgroup_path="yuki/run-1",
                    trusted_cgroup_mount_root_fd=44,
                    expected_uid=1000,
                    expected_gid=1001,
                )

def test_observer_rejects_pid_namespace_change_during_observation():
    isolation = SimpleNamespace(uid=(1000,) * 4, gid=(1001,) * 4)
    membership = SimpleNamespace(verified=True, process_start_time=987654)
    with (
        patch("evaluation.gate_process_observer.PinnedLinuxProcess.open", return_value=FakeProcess()),
        patch("evaluation.gate_process_observer.inspect_linux_process_isolation", return_value=isolation),
        patch("evaluation.gate_process_observer.verify_process_cgroup_membership_pinned", return_value=membership),
        patch("evaluation.gate_process_observer.open_pinned_cgroup_directory", side_effect=lambda *_: FakeCgroup()),
        patch("evaluation.gate_process_observer.pinned_cgroup_contains_pid", return_value=True),
        patch("evaluation.gate_process_observer.os.fstat", return_value=SimpleNamespace(st_ino=7788)),
        patch("evaluation.gate_process_observer._read_pid_namespace_inode", side_effect=(8899, 9900)),
    ):
        with pytest.raises(ProcessLookupError, match="PID namespace changed"):
            observe_gate_process_identity(
                container_id="a" * 64,
                host_pid=321,
                expected_host_pid=321,
                expected_relative_cgroup_path="yuki/run-1",
                trusted_cgroup_mount_root_fd=44,
                expected_uid=1000,
                expected_gid=1001,
            )

def test_container_observer_inspects_exact_created_container_before_kernel_observation():
    from core.execution_gate_docker_lifecycle import CreatedGateContainer, DockerGateContainerClient
    from evaluation.gate_process_observer import observe_gate_container_process_identity

    container = CreatedGateContainer("yuki-" + "b" * 32, "a" * 64)
    runtime = SimpleNamespace(container_id="a" * 64, host_pid=4321)
    docker = DockerGateContainerClient(
        docker_binary="/usr/bin/docker", docker_host="unix:///run/docker.sock",
    )
    expected = object()
    with patch.object(docker, "inspect_running_identity", Mock(return_value=runtime)) as inspect, patch(
        "evaluation.gate_process_observer.observe_gate_process_identity",
        return_value=expected,
    ) as observe:
        result = observe_gate_container_process_identity(
            docker,
            container,
            expected_labels={"yuki.task_id": "task-1"},
            expected_image="gate@sha256:" + "c" * 64,
            expected_relative_cgroup_path="yuki/run-1",
            trusted_cgroup_mount_root_fd=44,
            expected_uid=1000,
            expected_gid=1001,
        )
    assert result is expected
    inspect.assert_called_once_with(
        container,
        expected_labels={"yuki.task_id": "task-1"},
        expected_image="gate@sha256:" + "c" * 64,
    )
    observe.assert_called_once_with(
        container_id="a" * 64,
        host_pid=4321,
        expected_host_pid=4321,
        expected_relative_cgroup_path="yuki/run-1",
        trusted_cgroup_mount_root_fd=44,
        expected_uid=1000,
        expected_gid=1001,
    )


def test_container_observer_rejects_non_lifecycle_client_and_record():
    from evaluation.gate_process_observer import observe_gate_container_process_identity

    with pytest.raises(TypeError, match="Docker lifecycle client"):
        observe_gate_container_process_identity(
            object(),
            object(),
            expected_labels={},
            expected_image="gate@sha256:" + "c" * 64,
            expected_relative_cgroup_path="yuki/run-1",
            trusted_cgroup_mount_root_fd=44,
            expected_uid=1000,
            expected_gid=1001,
        )
