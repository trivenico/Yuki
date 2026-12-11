import tempfile
import unittest
from pathlib import Path

from core.sandbox_process_tree import (
    LinuxProcessObservation,
    LinuxProcessTreeSnapshot,
    correlate_complete_linux_process_tree,
    observe_linux_process_tree,
)


BOOT_ID = "12345678-1234-1234-1234-123456789abc"


def stat_line(pid, parent, start, comm="worker (nested)"):
    fields = ["S", str(parent)] + ["0"] * 17 + [str(start)]
    return f"{pid} ({comm}) " + " ".join(fields)


class LinuxSandboxProcessTreeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.proc = Path(self.temp.name)
        boot = self.proc / "sys/kernel/random"
        boot.mkdir(parents=True)
        (boot / "boot_id").write_text(BOOT_ID + "\n", encoding="ascii")

    def tearDown(self):
        self.temp.cleanup()

    def add_process(self, pid, parent, start, comm="worker (nested)"):
        directory = self.proc / str(pid)
        directory.mkdir()
        (directory / "stat").write_text(
            stat_line(pid, parent, start, comm), encoding="ascii",
        )

    def test_builds_descendant_tree_with_comm_parentheses(self):
        self.add_process(10, 1, 100)
        self.add_process(11, 10, 110)
        self.add_process(12, 11, 120)
        self.add_process(20, 1, 200)
        snapshot = observe_linux_process_tree(proc_root=self.proc)
        self.assertTrue(snapshot.complete)
        self.assertEqual([p.pid for p in snapshot.descendants_of(10)], [11, 12])

    def test_marks_racing_or_malformed_process_as_incomplete(self):
        self.add_process(10, 1, 100)
        bad = self.proc / "11"
        bad.mkdir()
        (bad / "stat").write_text("malformed", encoding="ascii")
        snapshot = observe_linux_process_tree(proc_root=self.proc)
        self.assertFalse(snapshot.complete)
        self.assertEqual(snapshot.unreadable_processes, 1)

    def test_process_count_bound_marks_snapshot_incomplete(self):
        self.add_process(10, 1, 100)
        self.add_process(11, 10, 110)
        snapshot = observe_linux_process_tree(proc_root=self.proc, max_processes=1)
        self.assertFalse(snapshot.complete)
        self.assertEqual(len(snapshot.processes), 1)

    def test_rejects_invalid_bounds(self):
        with self.assertRaisesRegex(ValueError, "process_limit_invalid"):
            observe_linux_process_tree(proc_root=self.proc, max_processes=True)

    def test_correlates_only_exact_root_identity_on_complete_snapshot(self):
        snapshot = LinuxProcessTreeSnapshot(
            host_boot_id=BOOT_ID,
            processes=(
                LinuxProcessObservation(10, 1, 100),
                LinuxProcessObservation(11, 10, 110),
            ),
            complete=True,
            unreadable_processes=0,
            scanned_processes=2,
        )
        result = correlate_complete_linux_process_tree(
            snapshot, root_pid=10, expected_start_time_ticks=100,
            expected_host_boot_id=BOOT_ID,
        )
        self.assertEqual(result.root, LinuxProcessObservation(10, 1, 100))
        self.assertEqual(result.descendants, (LinuxProcessObservation(11, 10, 110),))

    def test_rejects_incomplete_snapshot_even_if_root_was_seen(self):
        snapshot = LinuxProcessTreeSnapshot(
            host_boot_id=BOOT_ID,
            processes=(LinuxProcessObservation(10, 1, 100),),
            complete=False,
            unreadable_processes=1,
            scanned_processes=1,
        )
        with self.assertRaisesRegex(RuntimeError, "snapshot_incomplete"):
            correlate_complete_linux_process_tree(
                snapshot, root_pid=10, expected_start_time_ticks=100,
                expected_host_boot_id=BOOT_ID,
            )

    def test_rejects_nul_containing_stat_record(self):
        directory = self.proc / "10"
        directory.mkdir()
        (directory / "stat").write_bytes(
            stat_line(10, 1, 100).encode("ascii") + b"\\x00",
        )
        snapshot = observe_linux_process_tree(proc_root=self.proc)
        self.assertFalse(snapshot.complete)
        self.assertEqual(snapshot.unreadable_processes, 1)

    def test_does_not_follow_numeric_procfs_symlink(self):
        outside = self.proc / "outside"
        outside.mkdir()
        (outside / "stat").write_text(stat_line(10, 1, 100), encoding="ascii")
        (self.proc / "10").symlink_to(outside, target_is_directory=True)
        snapshot = observe_linux_process_tree(proc_root=self.proc)
        self.assertFalse(snapshot.complete)
        self.assertEqual(snapshot.processes, ())
        self.assertEqual(snapshot.unreadable_processes, 1)

    def test_rejects_pid_reuse_and_prior_boot(self):
        snapshot = LinuxProcessTreeSnapshot(
            host_boot_id=BOOT_ID,
            processes=(LinuxProcessObservation(10, 1, 101),),
            complete=True,
            unreadable_processes=0,
            scanned_processes=1,
        )
        with self.assertRaisesRegex(RuntimeError, "root_identity_mismatch"):
            correlate_complete_linux_process_tree(
                snapshot, root_pid=10, expected_start_time_ticks=100,
                expected_host_boot_id=BOOT_ID,
            )
        with self.assertRaisesRegex(RuntimeError, "boot_mismatch"):
            correlate_complete_linux_process_tree(
                snapshot, root_pid=10, expected_start_time_ticks=101,
                expected_host_boot_id="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
            )


if __name__ == "__main__":
    unittest.main()
