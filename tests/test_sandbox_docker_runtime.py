"""Tests for the read-only Docker CLI adapter; authored, not executed."""
import json
import os
import tempfile
import unittest
from unittest.mock import patch

from core.sandbox_command_collector import BoundedCommandResult
from core.sandbox_docker_runtime import (
    DockerRuntimeAdapterError,
    TrustedDockerEndpoint,
    _assert_trusted_parent_chain,
    observe_expected_docker_containers,
)


CONTAINER = "a" * 64
IMAGE_REFERENCE = "registry.example/yuki@sha256:" + "b" * 64
IMAGE_ID = "sha256:" + "c" * 64
LABELS = {
    "io.yuki.sandbox.attempt": "attempt-123",
    "io.yuki.sandbox.supervisor": "host-1",
}
ENDPOINT = TrustedDockerEndpoint(
    executable="/usr/bin/docker",
    socket_path="/run/docker.sock",
    config_directory="/etc/yuki/docker-empty-config",
    socket_owner_uid=0,
    socket_group_gid=998,
    config_owner_uid=0,
)


def inspect_json():
    return json.dumps([{
        "Id": CONTAINER,
        "Image": IMAGE_ID,
        "Config": {"Image": IMAGE_REFERENCE, "Labels": LABELS},
        "State": {"Running": True},
    }]).encode()


class DockerRuntimeAdapterTests(unittest.TestCase):
    @patch("core.sandbox_docker_runtime._preflight_trusted_paths")
    @patch("core.sandbox_docker_runtime.run_bounded_command")
    def test_uses_explicit_endpoint_and_read_only_ps_then_inspect(self, run, _preflight):
        run.side_effect = [
            BoundedCommandResult(0, (CONTAINER + "\n").encode(), b"", 0.01),
            BoundedCommandResult(0, inspect_json(), b"", 0.02),
        ]
        result = observe_expected_docker_containers(
            endpoint=ENDPOINT,
            expected_container_ids=(CONTAINER,),
            expected_labels=LABELS,
            expected_image_reference=IMAGE_REFERENCE,
            expected_image_id=IMAGE_ID,
        )
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].container_id, CONTAINER)
        first_argv = run.call_args_list[0].args[0]
        second_argv = run.call_args_list[1].args[0]
        self.assertIn("--host", first_argv)
        self.assertIn("unix:///run/docker.sock", first_argv)
        self.assertIn("ps", first_argv)
        self.assertIn("inspect", second_argv)
        self.assertNotIn("start", first_argv + second_argv)
        self.assertNotIn("run", first_argv + second_argv)
        self.assertEqual(run.call_args_list[0].kwargs["environment"], {})

    @patch("core.sandbox_docker_runtime._preflight_trusted_paths")
    @patch("core.sandbox_docker_runtime.run_bounded_command")
    def test_rejects_listing_that_does_not_match_expected_container(self, run, _preflight):
        run.return_value = BoundedCommandResult(0, ("d" * 64 + "\n").encode(), b"", 0.01)
        with self.assertRaisesRegex(DockerRuntimeAdapterError, "listing_identity_mismatch"):
            observe_expected_docker_containers(
                endpoint=ENDPOINT,
                expected_container_ids=(CONTAINER,),
                expected_labels=LABELS,
                expected_image_reference=IMAGE_REFERENCE,
                expected_image_id=IMAGE_ID,
            )
        run.assert_called_once()

    @patch("core.sandbox_docker_runtime._preflight_trusted_paths")
    @patch("core.sandbox_docker_runtime.run_bounded_command")
    def test_rejects_unpinned_image_before_runtime_call(self, run, _preflight):
        with self.assertRaisesRegex(DockerRuntimeAdapterError, "expected_image_identity_invalid"):
            observe_expected_docker_containers(
                endpoint=ENDPOINT,
                expected_container_ids=(CONTAINER,),
                expected_labels=LABELS,
                expected_image_reference="registry.example/yuki:latest",
                expected_image_id=IMAGE_ID,
            )
        run.assert_not_called()
        _preflight.assert_not_called()

    def test_rejects_symlinked_endpoint_parent_directory(self):
        with tempfile.TemporaryDirectory() as temporary:
            real_parent = os.path.join(temporary, "real")
            os.mkdir(real_parent)
            linked_parent = os.path.join(temporary, "linked")
            os.symlink(real_parent, linked_parent)
            with self.assertRaisesRegex(DockerRuntimeAdapterError, "parent_not_host_trusted"):
                _assert_trusted_parent_chain(os.path.join(linked_parent, "docker.sock"))

    def test_rejects_invalid_endpoint_and_expected_identity_before_runtime_call(self):
        invalid = TrustedDockerEndpoint(
            executable="docker", socket_path="/run/docker.sock",
            config_directory="/etc/yuki/docker-empty-config",
            socket_owner_uid=0, socket_group_gid=998, config_owner_uid=0,
        )
        with self.assertRaisesRegex(DockerRuntimeAdapterError, "path_invalid"):
            observe_expected_docker_containers(
                endpoint=invalid,
                expected_container_ids=(CONTAINER,),
                expected_labels=LABELS,
                expected_image_reference=IMAGE_REFERENCE,
                expected_image_id=IMAGE_ID,
            )
        with self.assertRaisesRegex(DockerRuntimeAdapterError, "expected_container_ids_invalid"):
            observe_expected_docker_containers(
                endpoint=ENDPOINT,
                expected_container_ids=("short-id",),
                expected_labels=LABELS,
                expected_image_reference=IMAGE_REFERENCE,
                expected_image_id=IMAGE_ID,
            )


if __name__ == "__main__":
    unittest.main()
