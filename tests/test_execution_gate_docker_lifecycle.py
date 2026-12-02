import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from core.execution_gate_docker import build_gate_container_create_argv
from core.execution_gate_docker_lifecycle import (
    CreatedGateContainer, DockerGateContainerClient, DockerGateContainerNotFound,
    ExecutionGateDockerLifecycleError, _bounded_subprocess_run,
)
from core.sandbox_policy import SandboxPolicy


CONTAINER_ID = "a" * 64
CONTAINER_NAME = "yuki-" + "b" * 32
IMAGE = "python@sha256:" + "c" * 64


class DockerGateContainerClientTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.docker = root / "docker"
        self.docker.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        self.docker.chmod(0o700)
        self.workspace = root / "workspace"
        self.workspace.mkdir()
        self.gate_dir = root / "gate"
        self.gate_dir.mkdir(mode=0o700)
        self.calls = []
        self.responses = []

        def runner(argv, **kwargs):
            self.calls.append((argv, kwargs))
            response = self.responses.pop(0)
            if isinstance(response, BaseException):
                raise response
            return response

        self.client = DockerGateContainerClient(
            docker_binary=str(self.docker), docker_host="unix:///run/user/1000/docker.sock",
            runner=runner,
        )
        self.labels = {
            "yuki.managed_by": "yuki", "yuki.task_id": "task-1",
            "yuki.worker_id": "worker-1", "yuki.owner_sha256": "d" * 64,
            "yuki.profile_id": "python-review",
            "yuki.image_digest": "sha256:" + "c" * 64,
            "com.yuki.execution-reservation": "e" * 64,
        }
        self.argv = build_gate_container_create_argv(
            docker_binary=str(self.docker), policy=SandboxPolicy().validate(),
            image=IMAGE, workspace=str(self.workspace),
            gate_arguments=["--host-uid", str(os.getuid()), "--task-id", "task-1",
                            "--worker-id", "worker-1", "--spec-id", "python-review",
                            "--image", IMAGE],
            private_gate_directory=str(self.gate_dir), container_name=CONTAINER_NAME,
            apparmor_profile="docker-default", container_labels=self.labels,
        )

    @staticmethod
    def result(code=0, stdout=b"", stderr=b""):
        return SimpleNamespace(returncode=code, stdout=stdout, stderr=stderr)

    def test_reservation_label_lookup_returns_only_full_unique_daemon_ids(self):
        self.responses.append(self.result(stdout=(CONTAINER_ID + "\n").encode()))
        found = self.client.find_containers_by_reservation(reservation_id="e" * 64)
        self.assertEqual(found, [CONTAINER_ID])
        self.assertEqual(self.calls[0][0], [
            str(self.docker.resolve()), "ps", "--all", "--quiet", "--no-trunc",
            "--filter", "label=com.yuki.execution-reservation=" + "e" * 64,
        ])

    def test_reservation_label_lookup_preserves_multiple_matches_for_reconciliation(self):
        other_id = "f" * 64
        self.responses.append(self.result(stdout=(CONTAINER_ID + "\n" + other_id + "\n").encode()))
        found = self.client.find_containers_by_reservation(reservation_id="e" * 64)
        self.assertEqual(found, [CONTAINER_ID, other_id])

    def test_reservation_label_lookup_accepts_zero_matches(self):
        self.responses.append(self.result(stdout=b""))
        self.assertEqual(self.client.find_containers_by_reservation(reservation_id="e" * 64), [])

    def test_reservation_label_lookup_rejects_abbreviated_duplicate_and_malformed_ids(self):
        outputs = (b"short\n", (CONTAINER_ID + "\n" + CONTAINER_ID + "\n").encode(),
                   (CONTAINER_ID + "\nnot-an-id\n").encode())
        for output in outputs:
            self.responses.append(self.result(stdout=output))
            with self.assertRaisesRegex(ExecutionGateDockerLifecycleError, "malformed reservation-label"):
                self.client.find_containers_by_reservation(reservation_id="e" * 64)

    def test_reservation_label_lookup_fails_closed_when_daemon_unavailable(self):
        self.responses.append(self.result(code=1, stderr=b"Cannot connect to the Docker daemon"))
        with self.assertRaisesRegex(ExecutionGateDockerLifecycleError, "daemon state is unknown"):
            self.client.find_containers_by_reservation(reservation_id="e" * 64)

    def test_inspect_reservation_container_requires_exact_daemon_label(self):
        import json
        payload = [{
            "Id": CONTAINER_ID, "Name": "/" + CONTAINER_NAME,
            "Config": {"Image": IMAGE, "Labels": {
                "com.yuki.execution-reservation": "e" * 64,
            }},
            "State": {"Running": False, "Status": "created", "Pid": 0,
                      "ExitCode": 0, "OOMKilled": False},
            "HostConfig": {"RestartPolicy": {"Name": "no"}},
            "RestartCount": 0,
        }]
        self.responses.append(self.result(stdout=json.dumps(payload).encode()))
        inspected = self.client.inspect_reservation_container(
            container_id=CONTAINER_ID, reservation_id="e" * 64,
        )
        self.assertEqual(inspected["container_id"], CONTAINER_ID)

    def test_inspect_reservation_container_rejects_wrong_label(self):
        import json
        payload = [{
            "Id": CONTAINER_ID, "Name": "/" + CONTAINER_NAME,
            "Config": {"Image": IMAGE, "Labels": {
                "com.yuki.execution-reservation": "f" * 64,
            }},
            "State": {"Running": False, "Status": "created", "Pid": 0,
                      "ExitCode": 0, "OOMKilled": False},
            "HostConfig": {"RestartPolicy": {"Name": "no"}},
            "RestartCount": 0,
        }]
        self.responses.append(self.result(stdout=json.dumps(payload).encode()))
        with self.assertRaisesRegex(ExecutionGateDockerLifecycleError, "exact expected provisioning"):
            self.client.inspect_reservation_container(
                container_id=CONTAINER_ID, reservation_id="e" * 64,
            )

    def test_gate_create_does_not_keep_interactive_stdin_open(self):
        self.assertNotIn("--interactive", self.argv)
        self.assertNotIn("-i", self.argv)

    def test_create_returns_full_daemon_id_then_start_uses_that_id(self):
        self.responses.extend([
            self.result(stdout=(CONTAINER_ID + "\n").encode()),
            self.result(stdout=(CONTAINER_ID + "\n").encode()),
        ])
        container = self.client.create(argv=self.argv, container_name=CONTAINER_NAME)
        self.assertEqual(container, CreatedGateContainer(CONTAINER_NAME, CONTAINER_ID))
        self.client.start(container)
        self.assertEqual(self.calls[0][0], self.argv)
        self.assertEqual(self.calls[1][0], [str(self.docker.resolve()), "start", CONTAINER_ID])
        self.assertEqual(self.calls[0][1]["env"]["DOCKER_HOST"], "unix:///run/user/1000/docker.sock")

    def test_invalid_create_id_does_not_delete_container_by_name(self):
        self.responses.append(self.result(stdout=b"short-id\n"))
        with self.assertRaisesRegex(ExecutionGateDockerLifecycleError, "create outcome is uncertain.*cleanup could not be verified"):
            self.client.create(argv=self.argv, container_name=CONTAINER_NAME)
        self.assertEqual(len(self.calls), 1)

    def test_create_name_collision_does_not_inspect_or_remove_existing_container(self):
        self.responses.append(self.result(code=1, stderr=b"Conflict. The container name is already in use"))
        with self.assertRaisesRegex(ExecutionGateDockerLifecycleError, "refused to create"):
            self.client.create(argv=self.argv, container_name=CONTAINER_NAME)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.calls[0][0], self.argv)

    def test_create_daemon_error_preserves_generated_name_without_cleanup_attempt(self):
        self.responses.append(self.result(code=1, stderr=b"daemon disconnected"))
        with self.assertRaisesRegex(ExecutionGateDockerLifecycleError, "refused to create"):
            self.client.create(argv=self.argv, container_name=CONTAINER_NAME)
        self.assertEqual(len(self.calls), 1)

    def test_create_interruption_does_not_delete_by_generated_name(self):
        self.responses.append(KeyboardInterrupt())
        with self.assertRaisesRegex(ExecutionGateDockerLifecycleError, "create outcome is uncertain.*cleanup could not be verified"):
            self.client.create(argv=self.argv, container_name=CONTAINER_NAME)
        self.assertEqual(len(self.calls), 1)

    def test_verify_created_container_accepts_exact_daemon_identity(self):
        import json
        payload = [{
            "Id": CONTAINER_ID, "Name": "/" + CONTAINER_NAME,
            "Config": {"Image": IMAGE, "Labels": self.labels,
                       "Entrypoint": ["/usr/local/bin/yuki-execution-gate"],
                       "Cmd": ["--host-uid", "1000"], "User": "1000:1000",
                       "WorkingDir": "/workspace", "OpenStdin": False,
                       "Tty": False, "AttachStdin": False},
            "HostConfig": {"Tmpfs": {"/tmp": "rw,noexec,nosuid,nodev,size=256m"},
                           "AutoRemove": True, "Init": False, "ReadonlyRootfs": True, "Privileged": False, "CapDrop": ["ALL"],
                           "CapAdd": None, "Devices": None, "DeviceRequests": None,
                           "SecurityOpt": ["no-new-privileges:true", "apparmor=docker-default"],
                           "NetworkMode": "none", "Memory": 512 * 1024 * 1024,
                           "MemorySwap": 512 * 1024 * 1024, "NanoCpus": 1_000_000_000,
                           "PidsLimit": 32, "RestartPolicy": {"Name": "", "MaximumRetryCount": 0}},
            "RestartCount": 0,
            "Mounts": [
                {"Type": "bind", "Source": "/workspace-host", "Destination": "/workspace", "RW": False},
                {"Type": "bind", "Source": "/gate-host", "Destination": "/run/yuki-gate", "RW": False},
            ],
            "State": {"Running": False, "Status": "created", "Pid": 0},
        }]
        self.responses.append(self.result(stdout=json.dumps(payload).encode()))
        container = CreatedGateContainer(CONTAINER_NAME, CONTAINER_ID)
        self.client.verify_created_container(
            container=container, expected_image=IMAGE, expected_labels=self.labels,
            expected_entrypoint="/usr/local/bin/yuki-execution-gate",
            expected_cmd=["--host-uid", "1000"], expected_user="1000:1000",
            expected_apparmor_profile="docker-default", expected_memory_mb=512,
            expected_cpu_millis=1000, expected_max_processes=32,
            expected_workspace="/workspace-host", expected_workspace_writable=False,
            expected_gate_directory="/gate-host",
        )
        self.assertEqual(self.calls[0][0][-3:], ["--type", "container", CONTAINER_ID])

    def test_verify_created_container_removes_identity_or_state_mismatches(self):
        import json
        good_config = {
            "Image": IMAGE, "Labels": self.labels,
            "Entrypoint": ["/usr/local/bin/yuki-execution-gate"],
            "Cmd": ["--host-uid", "1000"], "User": "1000:1000",
            "WorkingDir": "/workspace", "OpenStdin": False,
            "Tty": False, "AttachStdin": False,
        }
        good_host = {
            "Tmpfs": {"/tmp": "rw,noexec,nosuid,nodev,size=256m"},
            "AutoRemove": True, "Init": False, "ReadonlyRootfs": True, "Privileged": False, "CapDrop": ["ALL"],
            "CapAdd": [], "Devices": [], "DeviceRequests": [],
            "SecurityOpt": ["no-new-privileges:true", "apparmor=docker-default"],
            "NetworkMode": "none", "Memory": 512 * 1024 * 1024,
            "MemorySwap": 512 * 1024 * 1024, "NanoCpus": 1_000_000_000,
            "PidsLimit": 32, "RestartPolicy": {"Name": "", "MaximumRetryCount": 0},
        }
        cases = (
            {"Name": "/yuki-" + "e" * 32},
            {"Config": {"Image": "python:latest", "Labels": self.labels}},
            {"Config": {**good_config, "Labels": {**self.labels, "yuki.task_id": "other"}}},
            {"Config": {**good_config, "Entrypoint": ["/bin/sh"]}},
            {"Config": {**good_config, "Cmd": ["--unexpected"]}},
            {"Config": {**good_config, "User": "0:0"}},
            {"Config": {**good_config, "WorkingDir": "/"}},
            {"Config": {**good_config, "OpenStdin": True}},
            {"Config": {**good_config, "Tty": True}},
            {"Config": {**good_config, "AttachStdin": True}},
            {"HostConfig": {**good_host, "Tmpfs": {}}},
            {"HostConfig": {**good_host, "Tmpfs": {"/tmp": "rw,exec"}}},
            {"HostConfig": {**good_host, "AutoRemove": False}},
            {"HostConfig": {**good_host, "Init": True}},
            {"HostConfig": {**good_host, "ReadonlyRootfs": False}},
            {"HostConfig": {**good_host, "Privileged": True}},
            {"HostConfig": {**good_host, "CapDrop": []}},
            {"HostConfig": {**good_host, "CapAdd": ["SYS_ADMIN"]}},
            {"HostConfig": {**good_host, "Devices": [{"PathOnHost": "/dev/null"}]}},
            {"HostConfig": {**good_host, "DeviceRequests": [{"Count": -1}]}},
            {"HostConfig": {**good_host, "SecurityOpt": []}},
            {"HostConfig": {**good_host, "SecurityOpt": ["no-new-privileges:true", "apparmor=unconfined"]}},
            {"HostConfig": {**good_host, "Memory": 0}},
            {"HostConfig": {**good_host, "MemorySwap": 0}},
            {"HostConfig": {**good_host, "NanoCpus": 0}},
            {"HostConfig": {**good_host, "PidsLimit": 0}},
            {"HostConfig": {**good_host, "NetworkMode": "bridge"}},
            {"Mounts": [
                {"Type": "bind", "Source": "/workspace-host", "Destination": "/workspace", "RW": True},
                {"Type": "bind", "Source": "/gate-host", "Destination": "/run/yuki-gate", "RW": True},
            ]},
            {"Mounts": [
                {"Type": "bind", "Source": "/attacker-workspace", "Destination": "/workspace", "RW": False},
                {"Type": "bind", "Source": "/gate-host", "Destination": "/run/yuki-gate", "RW": True},
            ]},
            {"Mounts": [
                {"Type": "bind", "Source": "/workspace-host", "Destination": "/workspace", "RW": False},
            ]},
            {"Mounts": [
                {"Type": "bind", "Source": "/workspace-host", "Destination": "/workspace", "RW": False},
                {"Type": "bind", "Source": "/gate-host", "Destination": "/run/yuki-gate", "RW": False},
                {"Type": "bind", "Source": "/unexpected-host", "Destination": "/etc/hosts", "RW": False},
            ]},
            {"Mounts": [
                {"Type": "bind", "Source": "/workspace-host", "Destination": "/workspace", "RW": False},
                {"Type": "bind", "Source": "/gate-host", "Destination": "/run/yuki-gate", "RW": False},
                {"Type": "bind", "Source": "/gate-host", "Destination": "/run/yuki-gate", "RW": False},
            ]},
            {"Mounts": [
                {"Type": "bind", "Source": "/workspace-host", "Destination": "/workspace", "RW": 0},
                {"Type": "bind", "Source": "/gate-host", "Destination": "/run/yuki-gate", "RW": False},
            ]},
            {"State": {"Running": True, "Status": "running", "Pid": 1234}},
            {"State": {"Running": False, "Status": "created", "Pid": 1234}},
            {"HostConfig": {**good_host, "RestartPolicy": {"Name": "always", "MaximumRetryCount": 0}}},
            {"HostConfig": {**good_host, "RestartPolicy": {"Name": "on-failure", "MaximumRetryCount": 3}}},
            {"HostConfig": {**good_host, "RestartPolicy": {"Name": "no", "MaximumRetryCount": 1}}},
            {"HostConfig": {**good_host, "RestartPolicy": {"Name": ""}}},
            {"HostConfig": {**good_host, "RestartPolicy": None}},
            {"RestartCount": 1},
        )
        for overrides in cases:
            with self.subTest(overrides=overrides):
                self.calls.clear()
                payload = [{
                    "Id": CONTAINER_ID, "Name": "/" + CONTAINER_NAME,
                    "Config": {"Image": IMAGE, "Labels": self.labels,
                               "Entrypoint": ["/usr/local/bin/yuki-execution-gate"],
                               "Cmd": ["--host-uid", "1000"], "User": "1000:1000",
                               "WorkingDir": "/workspace", "OpenStdin": False,
                               "Tty": False, "AttachStdin": False},
                    "HostConfig": {"Tmpfs": {"/tmp": "rw,noexec,nosuid,nodev,size=256m"},
                                   "AutoRemove": True, "Init": False,
                                   "ReadonlyRootfs": True, "CapDrop": ["ALL"],
                                   "SecurityOpt": ["no-new-privileges:true"], "NetworkMode": "none",
                                   "RestartPolicy": {"Name": "", "MaximumRetryCount": 0}},
                    "RestartCount": 0,
                    "State": {"Running": False, "Status": "created", "Pid": 0},
                    **overrides,
                }]
                self.responses.extend([
                    self.result(stdout=json.dumps(payload).encode()), self.result(),
                    self.result(code=1, stderr=b"Error: No such object: " + CONTAINER_ID.encode()),
                ])
                with self.assertRaisesRegex(ExecutionGateDockerLifecycleError, "failed daemon identity verification"):
                    self.client.verify_created_container(
                        container=CreatedGateContainer(CONTAINER_NAME, CONTAINER_ID),
                        expected_image=IMAGE, expected_labels=self.labels,
                        expected_entrypoint="/usr/local/bin/yuki-execution-gate",
                        expected_cmd=["--host-uid", "1000"], expected_user="1000:1000",
                        expected_apparmor_profile="docker-default", expected_memory_mb=512,
                        expected_cpu_millis=1000, expected_max_processes=32,
                        expected_workspace="/workspace-host", expected_workspace_writable=False,
                        expected_gate_directory="/gate-host",
                    )
                self.assertEqual(self.calls[-2][0][-3:], ["rm", "-f", CONTAINER_ID])
                self.assertEqual(self.calls[-1][0][-3:], ["--type", "container", CONTAINER_ID])

    def test_start_failure_surfaces_unverified_cleanup(self):
        self.responses.extend([
            self.result(stdout=CONTAINER_ID.encode()),
            self.result(code=1, stderr=b"daemon disconnected"),
            self.result(code=1, stderr=b"connection refused"),
        ])
        container = self.client.create(argv=self.argv, container_name=CONTAINER_NAME)
        with self.assertRaisesRegex(ExecutionGateDockerLifecycleError, "start outcome is uncertain.*cleanup could not be verified"):
            self.client.start(container)

    def test_start_interruption_reconciles_container(self):
        self.responses.extend([
            self.result(stdout=CONTAINER_ID.encode()),
            KeyboardInterrupt(),
            self.result(),
            self.result(code=1, stderr=b"Error: No such object: " + CONTAINER_ID.encode()),
        ])
        container = self.client.create(argv=self.argv, container_name=CONTAINER_NAME)
        with self.assertRaises(KeyboardInterrupt):
            self.client.start(container)
        self.assertEqual(self.calls[2][0][-3:], ["rm", "-f", CONTAINER_ID])

    def test_start_failure_removes_container(self):
        self.responses.extend([
            self.result(stdout=CONTAINER_ID.encode()),
            self.result(code=1, stderr=b"start failed"),
            self.result(),
            self.result(code=1, stderr=b"Error: No such object: " + CONTAINER_ID.encode()),
        ])
        container = self.client.create(argv=self.argv, container_name=CONTAINER_NAME)
        with self.assertRaisesRegex(ExecutionGateDockerLifecycleError, "failed to start"):
            self.client.start(container)
        self.assertEqual(self.calls[2][0][-3:], ["rm", "-f", CONTAINER_ID])


    def test_create_timeout_preserves_ambiguous_container_for_operator_reconciliation(self):
        self.responses.append(subprocess.TimeoutExpired(cmd="docker create", timeout=10))
        with self.assertRaisesRegex(ExecutionGateDockerLifecycleError, "create outcome is uncertain.*cleanup could not be verified") as raised:
            self.client.create(argv=self.argv, container_name=CONTAINER_NAME)
        self.assertIn(CONTAINER_NAME, str(raised.exception))
        self.assertIn("daemon-label reconciliation", str(raised.exception))
        self.assertEqual(len(self.calls), 1)

    def test_start_timeout_reconciles_container_by_unique_name(self):
        self.responses.extend([
            self.result(stdout=CONTAINER_ID.encode()),
            subprocess.TimeoutExpired(cmd="docker start", timeout=10),
            self.result(),
            self.result(code=1, stderr=b"Error: No such object: " + CONTAINER_ID.encode()),
        ])
        container = self.client.create(argv=self.argv, container_name=CONTAINER_NAME)
        with self.assertRaisesRegex(ExecutionGateDockerLifecycleError, "could not complete"):
            self.client.start(container)
        self.assertEqual(
            self.calls[2][0],
            [str(self.docker.resolve()), "rm", "-f", CONTAINER_ID],
        )



    def test_remove_container_uses_full_daemon_id_and_verifies_absence(self):
        self.responses.extend([
            self.result(),
            self.result(code=1, stderr=b"Error: No such object: " + CONTAINER_ID.encode()),
        ])
        self.assertTrue(self.client.remove_container(container_id=CONTAINER_ID))
        self.assertEqual(self.calls[0][0][-3:], ["rm", "-f", CONTAINER_ID])
        self.assertEqual(self.calls[1][0][-3:], ["--type", "container", CONTAINER_ID])

    def test_remove_container_does_not_trust_success_when_id_still_exists(self):
        import json
        payload = [{
            "Id": CONTAINER_ID, "Name": "/" + CONTAINER_NAME,
            "Config": {"Image": IMAGE},
            "HostConfig": {"RestartPolicy": {"Name": "no"}},
            "RestartCount": 0,
            "State": {"Running": True, "Status": "running", "Pid": 4321, "ExitCode": 0, "OOMKilled": False},
        }]
        self.responses.extend([
            self.result(),
            self.result(stdout=json.dumps(payload).encode()),
            self.result(code=1, stderr=b"busy"),
            self.result(code=1, stderr=b"Error: No such object: " + CONTAINER_ID.encode()),
        ])
        self.assertTrue(self.client.remove_container(container_id=CONTAINER_ID))
        self.assertEqual(len(self.calls), 4)

    def test_remove_container_reconciles_explicit_absence(self):
        self.responses.extend([self.result(code=1, stderr=b"transport lost"), self.result(code=1, stderr=b"Error: No such object: " + CONTAINER_ID.encode())])
        self.assertTrue(self.client.remove_container(container_id=CONTAINER_ID))

    def test_remove_container_retries_once_when_inspect_confirms_presence(self):
        import json
        payload = [{"Id": CONTAINER_ID, "Name": "/" + CONTAINER_NAME,
            "Config": {"Image": IMAGE}, "HostConfig": {"RestartPolicy": {"Name": "no"}},
            "RestartCount": 0, "State": {"Running": False, "Status": "exited", "Pid": 0, "ExitCode": 0, "OOMKilled": False}}]
        self.responses.extend([self.result(code=1, stderr=b"busy"), self.result(stdout=json.dumps(payload).encode()), self.result(), self.result(code=1, stderr=b"Error: No such object: " + CONTAINER_ID.encode())])
        self.assertTrue(self.client.remove_container(container_id=CONTAINER_ID))
        self.assertEqual(len(self.calls), 4)

    def test_remove_container_fails_closed_on_daemon_disconnect(self):
        self.responses.extend([self.result(code=1, stderr=b"rm lost"), self.result(code=1, stderr=b"Cannot connect to the Docker daemon")])
        with self.assertRaisesRegex(ExecutionGateDockerLifecycleError, "state could not be reconciled"):
            self.client.remove_container(container_id=CONTAINER_ID)

    def test_remove_container_rejects_invalid_id_without_runner(self):
        with self.assertRaises(ValueError):
            self.client.remove_container(container_id="short")
        self.assertEqual(self.calls, [])

    def test_name_based_removal_api_is_not_exposed(self):
        self.assertFalse(hasattr(self.client, "remove"))

    def test_rejects_non_gate_create_argv_and_invalid_container_identity(self):
        with self.assertRaisesRegex(ValueError, "fixed-entrypoint"):
            self.client.create(argv=[str(self.docker), "create", IMAGE, "sh"], container_name=CONTAINER_NAME)
        with self.assertRaises(ValueError):
            self.client.start(CreatedGateContainer(CONTAINER_NAME, "short"))



    def test_inspect_container_returns_authoritative_running_state(self):
        import json
        payload = [{"Id": CONTAINER_ID, "Name": "/" + CONTAINER_NAME,
            "Config": {"Image": IMAGE}, "HostConfig": {"RestartPolicy": {"Name": "no"}},
            "RestartCount": 0, "State": {
            "Running": True, "Status": "running", "Pid": 4321, "ExitCode": 0, "OOMKilled": False,
        }}]
        self.responses.append(self.result(stdout=json.dumps(payload).encode()))
        state = self.client.inspect_container(container_id=CONTAINER_ID)
        self.assertTrue(state["running"])
        self.assertEqual(state["status"], "running")
        self.assertEqual(state["daemon_inspect"]["State"]["Pid"], 4321)
        self.assertEqual(state["daemon_inspect"]["Id"], CONTAINER_ID)
        self.assertEqual(self.calls[0][0][-3:], ["--type", "container", CONTAINER_ID])

    def test_inspect_container_returns_authoritative_exit_state(self):
        import json
        payload = [{"Id": CONTAINER_ID, "Name": "/" + CONTAINER_NAME,
            "Config": {"Image": IMAGE}, "HostConfig": {"RestartPolicy": {"Name": "no"}},
            "RestartCount": 0, "State": {
            "Running": False, "Status": "exited", "Pid": 0, "ExitCode": 17, "OOMKilled": False,
        }}]
        self.responses.append(self.result(stdout=json.dumps(payload).encode()))
        state = self.client.inspect_container(container_id=CONTAINER_ID)
        self.assertFalse(state["running"])
        self.assertEqual(state["exit_code"], 17)

    def test_inspect_container_fails_closed_on_daemon_disconnect(self):
        self.responses.append(self.result(code=1, stderr=b"Cannot connect to the Docker daemon"))
        with self.assertRaisesRegex(ExecutionGateDockerLifecycleError, "could not establish container state"):
            self.client.inspect_container(container_id=CONTAINER_ID)

    def test_inspect_container_rejects_malformed_or_mismatched_identity(self):
        import json
        self.responses.extend([
            self.result(stdout=b"not-json"),
            self.result(stdout=json.dumps([{"Id": "f" * 64, "Name": "/" + CONTAINER_NAME,
             "Config": {"Image": IMAGE}, "HostConfig": {"RestartPolicy": {"Name": "no"}},
             "RestartCount": 0, "State": {
                "Running": False, "Status": "exited", "Pid": 0, "ExitCode": 0, "OOMKilled": False,
            }}]).encode()),
        ])
        for _ in range(2):
            with self.assertRaisesRegex(ExecutionGateDockerLifecycleError, "malformed or mismatched"):
                self.client.inspect_container(container_id=CONTAINER_ID)

    def test_default_runner_bounds_stdout_and_stderr_capture(self):
        self.docker.write_text(
            "#!/bin/sh\nhead -c 70000 /dev/zero\nprintf x >&2\n",
            encoding="utf-8",
        )
        self.docker.chmod(0o700)
        with self.assertRaisesRegex(ExecutionGateDockerLifecycleError, "capture ceiling"):
            _bounded_subprocess_run(
                [str(self.docker)], stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                close_fds=True, timeout=2.0, check=False,
                env={"PATH": "/usr/bin:/bin", "LANG": "C"},
            )


    def test_inspect_container_returns_restart_and_immutable_configuration(self):
        import json
        payload = [{
            "Id": CONTAINER_ID, "Name": "/" + CONTAINER_NAME,
            "Config": {"Image": IMAGE}, "HostConfig": {"RestartPolicy": {"Name": "no"}},
            "RestartCount": 0, "State": {
                "Running": False, "Status": "exited", "Pid": 0, "ExitCode": 0, "OOMKilled": False,
            },
        }]
        self.responses.append(self.result(stdout=json.dumps(payload).encode()))
        state = self.client.inspect_container(container_id=CONTAINER_ID)
        self.assertEqual(state["name"], "/" + CONTAINER_NAME)
        self.assertEqual(state["image"], IMAGE)
        self.assertEqual(state["restart_policy"], "no")
        self.assertEqual(state["restart_count"], 0)

    def test_inspect_container_rejects_missing_restart_or_config_evidence(self):
        import json
        payload = [{
            "Id": CONTAINER_ID, "Name": "/" + CONTAINER_NAME,
            "Config": {"Image": IMAGE}, "HostConfig": {"RestartPolicy": {"Name": "no"}},
            "State": {"Running": False, "Status": "exited", "Pid": 0, "ExitCode": 0, "OOMKilled": False},
        }]
        self.responses.append(self.result(stdout=json.dumps(payload).encode()))
        with self.assertRaisesRegex(ExecutionGateDockerLifecycleError, "malformed or mismatched"):
            self.client.inspect_container(container_id=CONTAINER_ID)

    def test_inspect_container_rejects_missing_or_inconsistent_host_pid(self):
        import json
        cases = [
            {"Pid": -1, "Running": True, "Status": "running"},
            {"Pid": 0, "Running": True, "Status": "running"},
            {"Pid": 4321, "Running": False, "Status": "exited"},
            {"Pid": "4321", "Running": True, "Status": "running"},
        ]
        for state in cases:
            with self.subTest(state=state):
                payload = [{
                    "Id": CONTAINER_ID, "Name": "/" + CONTAINER_NAME,
                    "Config": {"Image": IMAGE}, "HostConfig": {"RestartPolicy": {"Name": "no"}},
                    "RestartCount": 0, "State": {
                        "Running": state["Running"], "Status": state["Status"],
                        "Pid": state["Pid"], "ExitCode": 0, "OOMKilled": False,
                    },
                }]
                self.responses.append(self.result(stdout=json.dumps(payload).encode()))
                with self.assertRaisesRegex(ExecutionGateDockerLifecycleError, "malformed or mismatched"):
                    self.client.inspect_container(container_id=CONTAINER_ID)

    def test_inspect_container_rejects_restart_policy_and_count_anomalies(self):
        import json
        cases = [
            {"RestartCount": 1, "HostConfig": {"RestartPolicy": {"Name": "always"}}},
            {"RestartCount": -1},
            {"HostConfig": {"RestartPolicy": {"Name": "invalid"}}},
        ]
        for overrides in cases:
            with self.subTest(overrides=overrides):
                payload = [{
                    "Id": CONTAINER_ID, "Name": "/" + CONTAINER_NAME,
                    "Config": {"Image": IMAGE}, "HostConfig": {"RestartPolicy": {"Name": "no"}},
                    "RestartCount": 0, "State": {
                        "Running": False, "Status": "exited", "Pid": 0, "ExitCode": 0, "OOMKilled": False,
                    }, **overrides,
                }]
                self.responses.append(self.result(stdout=json.dumps(payload).encode()))
                with self.assertRaisesRegex(ExecutionGateDockerLifecycleError, "malformed or mismatched"):
                    self.client.inspect_container(container_id=CONTAINER_ID)

    def test_follow_logs_does_not_spawn_process_when_selector_initialization_fails(self):
        marker = Path(self.temp.name) / "follower-started"
        self.docker.write_text(
            "#!/bin/sh\necho started > " + str(marker) + "\nwhile :; do sleep 1; done\n",
            encoding="utf-8",
        )
        self.docker.chmod(0o700)
        import selectors
        original = selectors.DefaultSelector

        class BrokenSelector:
            def __init__(self):
                raise OSError("injected selector initialization failure")

        selectors.DefaultSelector = BrokenSelector
        try:
            with self.assertRaisesRegex(OSError, "selector initialization failure"):
                self.client.follow_logs(
                    container_id=CONTAINER_ID, should_stop=lambda: None,
                    timeout_seconds=2.0, output_limit_bytes=4096,
                )
        finally:
            selectors.DefaultSelector = original
        self.assertFalse(marker.exists())

    def test_follow_logs_reaps_process_when_pipe_registration_fails(self):
        self.docker.write_text(
            "#!/bin/sh\\nwhile :; do printf x; sleep 0.02; done\\n",
            encoding="utf-8",
        )
        self.docker.chmod(0o700)
        import selectors
        original_selector = selectors.DefaultSelector
        original_popen = subprocess.Popen
        spawned = []

        class RegistrationFailureSelector:
            def __init__(self):
                self.closed = False

            def register(self, *args, **kwargs):
                raise OSError("injected pipe registration failure")

            def get_map(self):
                return {}

            def close(self):
                self.closed = True

        selector = RegistrationFailureSelector()

        def capture_popen(*args, **kwargs):
            process = original_popen(*args, **kwargs)
            spawned.append(process)
            return process

        selectors.DefaultSelector = lambda: selector
        subprocess.Popen = capture_popen
        try:
            with self.assertRaisesRegex(OSError, "pipe registration failure"):
                self.client.follow_logs(
                    container_id=CONTAINER_ID, should_stop=lambda: None,
                    timeout_seconds=2.0, output_limit_bytes=4096,
                )
        finally:
            subprocess.Popen = original_popen
            selectors.DefaultSelector = original_selector
        self.assertEqual(len(spawned), 1)
        self.assertIsNotNone(spawned[0].returncode)
        self.assertTrue(selector.closed)

    def test_follow_logs_reports_daemon_transport_failure_without_claiming_container_exit(self):
        self.docker.write_text(
            "#!/bin/sh\nprintf 'Cannot connect to the Docker daemon' >&2\nexit 1\n",
            encoding="utf-8",
        )
        self.docker.chmod(0o700)
        with self.assertRaisesRegex(
            ExecutionGateDockerLifecycleError,
            "log transport failed; container state is unknown.*cannot connect",
        ):
            self.client.follow_logs(
                container_id=CONTAINER_ID, should_stop=lambda: None,
                timeout_seconds=2.0, output_limit_bytes=4096,
            )

    def test_follow_logs_terminates_real_process_group_on_cancellation(self):
        self.docker.write_text(
            "#!/bin/sh\nwhile :; do printf x; sleep 0.02; done\n",
            encoding="utf-8",
        )
        self.docker.chmod(0o700)
        result = self.client.follow_logs(
            container_id=CONTAINER_ID,
            should_stop=lambda: "cancelled",
            timeout_seconds=2.0,
            output_limit_bytes=4096,
        )
        stdout, stderr, truncated, reason = result
        self.assertTrue(stdout)
        self.assertEqual(stderr, b"")
        self.assertFalse(truncated)
        self.assertEqual(reason, "cancelled")

    def test_follow_logs_rechecks_lease_while_output_stream_remains_open(self):
        self.docker.write_text(
            "#!/bin/sh\nwhile :; do printf x; sleep 0.02; done\n",
            encoding="utf-8",
        )
        self.docker.chmod(0o700)
        checks = []

        def lose_lease_after_multiple_polls():
            checks.append(len(checks))
            return "cancelled" if len(checks) >= 4 else None

        stdout, stderr, truncated, reason = self.client.follow_logs(
            container_id=CONTAINER_ID,
            should_stop=lose_lease_after_multiple_polls,
            timeout_seconds=2.0,
            output_limit_bytes=4096,
        )
        self.assertGreaterEqual(len(checks), 4)
        self.assertTrue(stdout)
        self.assertEqual(stderr, b"")
        self.assertFalse(truncated)
        self.assertEqual(reason, "cancelled")

    def test_follow_logs_reaps_process_group_when_stop_callback_is_interrupted(self):
        pid_file = Path(self.temp.name) / "follower.pid"
        self.docker.write_text(
            "#!/bin/sh\necho $$ > " + str(pid_file) + "\n"
            "trap '' TERM\nwhile :; do printf x; sleep 0.02; done\n",
            encoding="utf-8",
        )
        self.docker.chmod(0o700)

        def interrupt():
            raise KeyboardInterrupt()

        with self.assertRaises(KeyboardInterrupt):
            self.client.follow_logs(
                container_id=CONTAINER_ID, should_stop=interrupt,
                timeout_seconds=2.0, output_limit_bytes=4096,
            )
        pid = int(pid_file.read_text(encoding="utf-8").strip())
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)

    @unittest.skipUnless(os.name == "posix", "Docker gate lifecycle requires POSIX process groups")
    def test_bounded_docker_runner_reaps_process_group_after_wait_interruption(self):
        pid_file = Path(self.temp.name) / "docker-cli.pid"
        self.docker.write_text(
            "#!/bin/sh\n"
            "echo $$ > " + str(pid_file) + "\n"
            "trap '' TERM\n"
            "while :; do sleep 1; done\n",
            encoding="utf-8",
        )
        self.docker.chmod(0o700)
        original_popen = subprocess.Popen
        spawned = []

        def interrupt_first_wait(*args, **kwargs):
            process = original_popen(*args, **kwargs)
            # Ensure the child has started and recorded its PID before injecting
            # the interrupted wait; otherwise the assertion can race process startup.
            deadline = time.monotonic() + 2.0
            while not pid_file.exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            if not pid_file.exists():
                process.kill()
                process.wait(timeout=1.0)
                raise AssertionError("Docker CLI fixture did not start")
            original_wait = process.wait
            calls = [0]

            def wait(*, timeout=None):
                calls[0] += 1
                if calls[0] == 1:
                    raise KeyboardInterrupt()
                return original_wait(timeout=timeout)

            process.wait = wait
            spawned.append(process)
            return process

        subprocess.Popen = interrupt_first_wait
        try:
            with self.assertRaises(KeyboardInterrupt):
                _bounded_subprocess_run(
                    [str(self.docker)], stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    close_fds=True, timeout=2.0, check=False, env=os.environ.copy(),
                )
        finally:
            subprocess.Popen = original_popen

        self.assertEqual(len(spawned), 1)
        self.assertIsNotNone(spawned[0].returncode)
        pid = int(pid_file.read_text(encoding="utf-8").strip())
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)


    def test_follow_logs_terminates_real_process_group_on_deadline(self):
        self.docker.write_text(
            "#!/bin/sh\nwhile :; do printf x; sleep 0.02; done\n",
            encoding="utf-8",
        )
        self.docker.chmod(0o700)
        result = self.client.follow_logs(
            container_id=CONTAINER_ID,
            should_stop=lambda: None,
            timeout_seconds=0.1,
            output_limit_bytes=4096,
        )
        self.assertEqual(result[3], "timeout")
        self.assertFalse(result[2])

    def test_follow_logs_terminates_real_process_group_on_output_overflow(self):
        self.docker.write_text(
            "#!/bin/sh\nwhile :; do printf 'xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx'; done\n",
            encoding="utf-8",
        )
        self.docker.chmod(0o700)
        result = self.client.follow_logs(
            container_id=CONTAINER_ID,
            should_stop=lambda: None,
            timeout_seconds=2.0,
            output_limit_bytes=64,
        )
        self.assertTrue(result[2])
        self.assertEqual(result[3], "output_limit")
        self.assertLessEqual(len(result[0]) + len(result[1]), 64)



if __name__ == "__main__":
    unittest.main()
