import os
import tempfile
import unittest
from pathlib import Path

from core.linux_host_verifier import inspect_linux_sandbox_process
from core.sandbox_policy import SandboxPolicy, SandboxPolicyError
from core.sandbox_runtime import SandboxRuntimeError


def make_host_fixture(root: Path, *, uid=1000, seccomp=2, nnp=1, caps="0000000000000000",
                      cpu="50000 100000", memory="536870912", swap="0", pids="32"):
    proc = root / "proc"
    task = proc / "4321"
    (task / "ns").mkdir(parents=True)
    suffix = "S " + " ".join(["0"] * 18 + ["987654"])
    (task / "stat").write_text(f"4321 (sandbox worker) {suffix}\n", encoding="ascii")
    (task / "status").write_text(
        f"Uid:\t{uid}\t{uid}\t{uid}\t{uid}\n"
        "Gid:\t1001\t1001\t1001\t1001\n"
        f"NoNewPrivs:\t{nnp}\nSeccomp:\t{seccomp}\nCapEff:\t{caps}\n",
        encoding="ascii",
    )
    for name, inode in (("user", 11), ("pid", 12), ("mnt", 13), ("ipc", 14), ("net", 15)):
        (task / "ns" / name).symlink_to(f"{name}:[{inode}]")
    (task / "cgroup").write_text("0::/yuki/task-1\n", encoding="ascii")

    cg = root / "cgroup"
    (cg / "cgroup.controllers").write_text("cpu memory pids\n", encoding="ascii")
    leaf = cg / "yuki" / "task-1"
    leaf.mkdir(parents=True)
    (leaf / "cpu.max").write_text(cpu + "\n", encoding="ascii")
    (leaf / "memory.max").write_text(memory + "\n", encoding="ascii")
    (leaf / "memory.swap.max").write_text(swap + "\n", encoding="ascii")
    (leaf / "pids.max").write_text(pids + "\n", encoding="ascii")
    return proc, cg


@unittest.skipUnless(os.name == "posix", "Linux host verifier fixture requires POSIX filesystem semantics")
class LinuxHostVerifierTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.proc, self.cg = make_host_fixture(self.root)

    def inspect(self, policy=None):
        return inspect_linux_sandbox_process(
            4321, policy or SandboxPolicy(),
            proc_root=str(self.proc), cgroup_root=str(self.cg),
        )

    def test_reports_observed_controls_but_never_authorizes(self):
        result = self.inspect()
        controls = dict(result.observed_controls)
        self.assertTrue(controls["run_as_non_root"])
        self.assertTrue(controls["no_new_privileges"])
        self.assertTrue(controls["seccomp_filter_mode"])
        self.assertTrue(controls["drop_all_capabilities"])
        self.assertTrue(controls["cpu_quota_within_policy"])
        self.assertTrue(controls["memory_limit_within_policy"])
        self.assertTrue(controls["swap_disabled"])
        self.assertTrue(controls["process_limit_within_policy"])
        self.assertFalse(result.failed_controls)
        self.assertTrue(result.unknown_controls)
        self.assertFalse(result.eligible_for_execution)
        self.assertFalse(result.signed_evidence)

    def test_detects_privilege_and_resource_policy_violations(self):
        status = self.proc / "4321" / "status"
        status.write_text(
            "Uid:\\t0\\t0\\t0\\t0\\nGid:\\t1001\\t1001\\t1001\\t1001\\n"
            "NoNewPrivs:\\t0\\nSeccomp:\\t0\\nCapEff:\\t0000000000000001\\n",
            encoding="ascii",
        )
        leaf = self.cg / "yuki" / "task-1"
        (leaf / "cpu.max").write_text("max 100000\\n", encoding="ascii")
        (leaf / "memory.max").write_text("max\\n", encoding="ascii")
        (leaf / "memory.swap.max").write_text("max\\n", encoding="ascii")
        (leaf / "pids.max").write_text("max\\n", encoding="ascii")
        result = self.inspect()
        self.assertIn("run_as_non_root", result.failed_controls)
        self.assertIn("seccomp_filter_mode", result.failed_controls)
        self.assertIn("no_new_privileges", result.failed_controls)
        self.assertIn("drop_all_capabilities", result.failed_controls)
        self.assertIn("cpu_quota_within_policy", result.failed_controls)
        self.assertIn("memory_limit_within_policy", result.failed_controls)
        self.assertIn("swap_disabled", result.failed_controls)
        self.assertIn("process_limit_within_policy", result.failed_controls)

    def test_rejects_invalid_policy(self):
        with self.assertRaises(SandboxRuntimeError):
            self.inspect(SandboxPolicy(read_only_root=False))

    def test_missing_cgroup_membership_fails_closed(self):
        (self.proc / "4321" / "cgroup").write_text("2:cpu:/legacy\n", encoding="ascii")
        with self.assertRaises(SandboxRuntimeError):
            self.inspect()


if __name__ == "__main__":
    unittest.main()
