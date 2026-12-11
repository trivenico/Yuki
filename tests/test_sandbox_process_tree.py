import tempfile
import unittest
from pathlib import Path

from core.sandbox_process_tree import observe_linux_process_tree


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
        (boot / "boot_id").write_text(BOOT_ID + "\\n", encoding="ascii")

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


if __name__ == "__main__":
    unittest.main()
