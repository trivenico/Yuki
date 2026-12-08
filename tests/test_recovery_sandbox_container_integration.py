"""Opt-in integration test against a real Docker daemon and pinned test image.

Set YUKI_RECOVERY_SANDBOX_INTEGRATION=1, YUKI_RECOVERY_SANDBOX_IMAGE
(image@sha256:...), and optionally YUKI_CONTAINER_RUNTIME to run this test.
It is intentionally skipped on ordinary hosted CI where no dedicated daemon
and audited sandbox image are provisioned.
"""
import json
import os
import shutil
import subprocess
import tempfile
import unittest

from automation.recovery_rehearsal_subprocess import (
    RecoverySandboxWorkerConfig,
    SandboxIsolationProfile,
)


_ENABLED = os.environ.get("YUKI_RECOVERY_SANDBOX_INTEGRATION") == "1"


@unittest.skipUnless(_ENABLED, "dedicated recovery sandbox integration host not enabled")
class ContainerRuntimeEffectiveIsolationTests(unittest.TestCase):
    def test_effective_runtime_policy_and_in_container_probes(self):
        runtime = os.environ.get("YUKI_CONTAINER_RUNTIME") or shutil.which("docker")
        image = os.environ.get("YUKI_RECOVERY_SANDBOX_IMAGE", "")
        self.assertTrue(runtime and os.path.isabs(runtime), "YUKI_CONTAINER_RUNTIME must be an absolute executable path")
        self.assertRegex(image, r"^.+@sha256:[a-f0-9]{64}$", "YUKI_RECOVERY_SANDBOX_IMAGE must be digest pinned")
        digest = image.rsplit("@", 1)[1]
        profile = SandboxIsolationProfile(
            profile_id="recovery-integration-v1",
            image_digest=digest,
            network_disabled=True,
            read_only_root=True,
            production_credentials_absent=True,
            provider_credentials_absent=True,
            cpu_limit=1,
            memory_limit_bytes=256 * 1024 * 1024,
            pids_limit=32,
            scratch_limit_bytes=8 * 1024 * 1024,
        )
        script = r"""
import json, socket
checks = {}
try:
    with open('/yuki-root-write-probe', 'w') as stream:
        stream.write('unexpected')
    checks['root_read_only'] = False
except OSError:
    checks['root_read_only'] = True
try:
    with open('/backup/yuki-backup-write-probe', 'w') as stream:
        stream.write('unexpected')
    checks['backup_read_only'] = False
except OSError:
    checks['backup_read_only'] = True
try:
    with open('/tmp/yuki-scratch-probe', 'w') as stream:
        stream.write('ok')
    checks['scratch_writable'] = True
except OSError:
    checks['scratch_writable'] = False
sock = socket.socket()
sock.settimeout(0.5)
try:
    sock.connect(('192.0.2.1', 443))
    checks['network_denied'] = False
except OSError:
    checks['network_denied'] = True
finally:
    sock.close()
print(json.dumps(checks, sort_keys=True))
if not all(checks.values()):
    raise SystemExit(41)
"""
        with tempfile.TemporaryDirectory(prefix="yuki-recovery-backup-") as backup_dir:
            config = RecoverySandboxWorkerConfig(
                worker_host_id="dedicated-recovery-ci",
                dedicated_worker_host=True,
                runtime_executable=runtime,
                allowed_runtime_executables=(runtime,),
                image_reference=image,
                profile=profile,
                container_argv=("python", "-c", script),
                backup_directory=backup_dir,
            )
            launcher = config.build_launcher()
            run_argv = list(launcher.build_argv())
            self.assertEqual(run_argv[1], "run")
            # Keep the container alive long enough to inspect its effective
            # HostConfig, then start it and exercise the actual mount/network.
            create_argv = [run_argv[0], "create"] + [
                arg for arg in run_argv[2:] if arg != "--rm"
            ]
            container_id = subprocess.check_output(
                create_argv, text=True, stderr=subprocess.PIPE, timeout=30
            ).strip()
            try:
                inspected = json.loads(subprocess.check_output(
                    [runtime, "inspect", container_id], text=True,
                    stderr=subprocess.PIPE, timeout=30,
                ))[0]
                host = inspected["HostConfig"]
                self.assertEqual(host["NetworkMode"], "none")
                self.assertIs(host["ReadonlyRootfs"], True)
                self.assertIn("ALL", host["CapDrop"])
                self.assertEqual(host["PidsLimit"], profile.pids_limit)
                self.assertEqual(host["Memory"], profile.memory_limit_bytes)
                self.assertEqual(host["NanoCpus"], profile.cpu_limit * 1_000_000_000)
                self.assertTrue(any("no-new-privileges" in item for item in host["SecurityOpt"]))
                self.assertIn("/tmp", host["Tmpfs"])
                backup_mount = next(mount for mount in inspected["Mounts"] if mount["Destination"] == "/backup")
                self.assertIs(backup_mount["RW"], False)
                self.assertEqual(backup_mount["Mode"] and backup_mount["Mode"].find("ro") >= 0, True)

                output = subprocess.check_output(
                    [runtime, "start", "--attach", container_id],
                    text=True, stderr=subprocess.PIPE, timeout=45,
                )
                observed = json.loads(output.strip().splitlines()[-1])
                self.assertEqual(observed, {
                    "backup_read_only": True,
                    "network_denied": True,
                    "root_read_only": True,
                    "scratch_writable": True,
                })
            finally:
                subprocess.run([runtime, "rm", "-f", container_id], check=False, capture_output=True, timeout=30)


if __name__ == "__main__":
    unittest.main()
