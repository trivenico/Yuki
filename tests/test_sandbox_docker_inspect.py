import json
import unittest

from core.sandbox_policy import SandboxPolicy
from core.sandbox_runtime import SandboxRuntimeError
from core.sandbox_docker_inspect import inspect_docker_container_configuration


CONTAINER_ID = "a" * 64
IMAGE = "python@sha256:" + "b" * 64


def inspect_payload(**overrides):
    record = {
        "Id": CONTAINER_ID,
        "State": {"Running": True},
        "Config": {"Image": IMAGE, "User": "1000:1000"},
        "HostConfig": {
            "NetworkMode": "none",
            "ReadonlyRootfs": True,
            "Privileged": False,
            "CapDrop": ["ALL"],
            "SecurityOpt": ["no-new-privileges:true"],
            "Memory": 512 * 1024 * 1024,
            "MemorySwap": 512 * 1024 * 1024,
            "NanoCpus": 1_000_000_000,
            "PidsLimit": 32,
            "Tmpfs": {"/tmp": "rw,noexec,nosuid,nodev,size=256m"},
            "Binds": [],
            "Devices": [],
            "PidMode": "",
            "IpcMode": "private",
        },
        "Mounts": [
            {
                "Type": "bind",
                "Source": "/srv/yuki/workspace",
                "Destination": "/workspace",
                "RW": False,
            },
            {
                "Type": "tmpfs",
                "Source": "",
                "Destination": "/tmp",
                "RW": True,
            },
        ],
    }
    for path, value in overrides.items():
        target = record
        keys = path.split(".")
        for key in keys[:-1]:
            target = target[key]
        target[keys[-1]] = value
    return json.dumps([record])


class DockerInspectEvidenceTests(unittest.TestCase):
    def inspect(self, payload=None, policy=None):
        return inspect_docker_container_configuration(
            payload or inspect_payload(),
            expected_container_id=CONTAINER_ID,
            expected_image=IMAGE,
            expected_workspace_source="/srv/yuki/workspace",
            policy=policy or SandboxPolicy(),
            expected_uid=1000,
            expected_gid=1000,
        )

    def test_accepts_matching_reported_configuration_as_diagnostic_only(self):
        evidence = self.inspect()
        self.assertEqual(evidence.container_id, CONTAINER_ID)
        self.assertEqual(evidence.network_mode, "none")
        self.assertTrue(evidence.read_only_rootfs)
        self.assertTrue(evidence.cap_drop_all)
        self.assertTrue(evidence.no_new_privileges)
        self.assertEqual(evidence.evidence_class, "diagnostic_only")
        self.assertFalse(evidence.attested)
        self.assertIn("Docker daemon and inspect transport authenticity", evidence.unknown_controls)

    def test_rejects_container_identity_or_image_mismatch(self):
        with self.assertRaises(SandboxRuntimeError):
            self.inspect(inspect_payload(Id="c" * 64))
        with self.assertRaises(SandboxRuntimeError):
            self.inspect(inspect_payload(**{"Config.Image": "python:latest"}))

    def test_rejects_weakened_security_configuration(self):
        mutations = (
            {"HostConfig.ReadonlyRootfs": False},
            {"HostConfig.Privileged": True},
            {"HostConfig.CapDrop": []},
            {"HostConfig.SecurityOpt": []},
            {"HostConfig.NetworkMode": "host"},
            {"HostConfig.PidsLimit": 0},
            {"HostConfig.Memory": 0},
            {"HostConfig.Devices": [{"PathOnHost": "/dev/kvm"}]},
        )
        for mutation in mutations:
            with self.subTest(mutation=mutation), self.assertRaises(SandboxRuntimeError):
                self.inspect(inspect_payload(**mutation))

    def test_rejects_capability_additions_and_unsafe_tmpfs(self):
        mutations = (
            {"HostConfig.CapAdd": ["SYS_ADMIN"]},
            {"HostConfig.SecurityOpt": ["no-new-privileges:true", "seccomp=unconfined"]},
            {"HostConfig.Tmpfs": {"/tmp": "rw,size=256m"}},
            {"HostConfig.Tmpfs": {"/tmp": "rw,noexec,nosuid,nodev"}},
        )
        for mutation in mutations:
            with self.subTest(mutation=mutation), self.assertRaises(SandboxRuntimeError):
                self.inspect(inspect_payload(**mutation))

    def test_rejects_workspace_source_substitution(self):
        with self.assertRaisesRegex(SandboxRuntimeError, "workspace mount source"):
            self.inspect(inspect_payload(Mounts=[{
                "Type": "bind", "Source": "/etc",
                "Destination": "/workspace", "RW": False,
            }]))

    def test_rejects_mount_mode_mismatch_and_ambiguous_workspace(self):
        with self.assertRaises(SandboxRuntimeError):
            self.inspect(inspect_payload(Mounts=[{
                "Type": "bind", "Source": "/srv/yuki/workspace",
                "Destination": "/workspace", "RW": True,
            }]))
        with self.assertRaises(SandboxRuntimeError):
            self.inspect(inspect_payload(Mounts=[
                {"Type": "bind", "Source": "/srv/yuki/workspace", "Destination": "/workspace", "RW": False},
                {"Type": "bind", "Source": "/etc", "Destination": "/host-etc", "RW": False},
            ]))

    def test_explicit_workspace_write_policy_is_checked(self):
        policy = SandboxPolicy(capabilities=frozenset({"write_workspace"}))
        evidence = self.inspect(policy=policy, payload=inspect_payload(Mounts=[
            {
                "Type": "bind", "Source": "/srv/yuki/workspace",
                "Destination": "/workspace", "RW": True,
            },
            {
                "Type": "tmpfs", "Source": "",
                "Destination": "/tmp", "RW": True,
            },
        ]))
        self.assertFalse(evidence.workspace_read_only)

    def test_rejects_duplicate_json_keys_and_oversized_payload(self):
        duplicate = '[{"Id":"' + CONTAINER_ID + '","Id":"' + CONTAINER_ID + '"}]'
        with self.assertRaises(SandboxRuntimeError):
            self.inspect(duplicate)
        with self.assertRaises(SandboxRuntimeError):
            self.inspect(" " * (256 * 1024 + 1))

    def test_rejects_malformed_record_and_root_identity(self):
        for payload, uid, gid in (("{}", 1000, 1000), ("[]", 1000, 1000),
                                  (inspect_payload(), 0, 1000), (inspect_payload(), 1000, 0)):
            with self.subTest(uid=uid, gid=gid), self.assertRaises(SandboxRuntimeError):
                inspect_docker_container_configuration(
                    payload, expected_container_id=CONTAINER_ID,
                    expected_image=IMAGE, expected_workspace_source="/srv/yuki/workspace",
                    policy=SandboxPolicy(),
                    expected_uid=uid, expected_gid=gid,
                )


if __name__ == "__main__":
    unittest.main()
