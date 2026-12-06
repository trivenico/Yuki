import os
import subprocess
import sys
import unittest

from automation.process_identity import (
    capture_process_identity,
    process_group_is_stopped,
)


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux procfs is required")
class ProcessIdentityTests(unittest.TestCase):
    def test_identity_binds_host_boot_pid_start_ticks_group_and_session(self):
        child = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            start_new_session=True,
        )
        try:
            identity = capture_process_identity(host_id="worker-host-a", pid=child.pid)
            self.assertEqual(identity.pid, child.pid)
            self.assertEqual(identity.process_group_id, child.pid)
            self.assertEqual(identity.session_id, child.pid)
            self.assertFalse(
                process_group_is_stopped(identity, host_id="worker-host-a")
            )
            self.assertFalse(
                process_group_is_stopped(identity, host_id="different-host")
            )
        finally:
            child.kill()
            child.wait()
        self.assertTrue(process_group_is_stopped(identity, host_id="worker-host-a"))

    def test_capture_rejects_process_without_dedicated_session(self):
        with self.assertRaises(ValueError):
            capture_process_identity(host_id="worker-host-a", pid=os.getpid())

    def test_identity_validation_fails_closed(self):
        child = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            start_new_session=True,
        )
        try:
            identity = capture_process_identity(host_id="worker-host-a", pid=child.pid)
            self.assertFalse(process_group_is_stopped(identity, host_id=""))
        finally:
            child.kill()
            child.wait()


if __name__ == "__main__":
    unittest.main()
