import tempfile
import unittest
from pathlib import Path

from core.sandbox_host_identity import (
    observe_linux_process_identity,
    read_linux_host_boot_id,
    read_linux_process_start_time_ticks,
)


class LinuxSandboxHostIdentityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.proc = Path(self.temp.name)
        (self.proc / "sys/kernel/random").mkdir(parents=True)
        (self.proc / "sys/kernel/random/boot_id").write_text(
            "12345678-1234-1234-1234-123456789abc\\n", encoding="ascii",
        )
        process = self.proc / "4242"
        process.mkdir()
        fields = ["S"] + ["0"] * 19
        fields[19] = "987654"
        (process / "stat").write_text(
            "4242 (worker ) with spaces) " + " ".join(fields), encoding="ascii",
        )

    def tearDown(self):
        self.temp.cleanup()

    def test_reads_normalized_boot_id(self):
        self.assertEqual(
            read_linux_host_boot_id(proc_root=self.proc),
            "12345678-1234-1234-1234-123456789abc",
        )

    def test_parses_start_ticks_with_parentheses_in_comm(self):
        self.assertEqual(
            read_linux_process_start_time_ticks(4242, proc_root=self.proc),
            987654,
        )

    def test_observation_binds_pid_start_ticks_and_boot(self):
        observed = observe_linux_process_identity(
            4242, expected_start_time_ticks=987654, proc_root=self.proc,
        )
        self.assertEqual(observed.pid, 4242)
        self.assertEqual(observed.start_time_ticks, 987654)
        self.assertEqual(observed.host_boot_id, "12345678-1234-1234-1234-123456789abc")

    def test_rejects_pid_reuse_or_replaced_process(self):
        with self.assertRaisesRegex(RuntimeError, "identity_mismatch"):
            observe_linux_process_identity(
                4242, expected_start_time_ticks=111, proc_root=self.proc,
            )

    def test_rejects_invalid_pid(self):
        with self.assertRaisesRegex(ValueError, "pid_invalid"):
            read_linux_process_start_time_ticks(True, proc_root=self.proc)


if __name__ == "__main__":
    unittest.main()
