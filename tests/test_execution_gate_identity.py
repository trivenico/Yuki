import re
import tempfile
import unittest
from pathlib import Path

from core.execution_gate_identity import (
    ExecutionGateIdentityBinder,
    ExecutionGateIdentityError,
    LinuxGateProcessIdentityResolver,
    LinuxGateExecTransitionObserver,
)


class FakeListener:
    def __init__(self):
        self.bound = []

    def bind_gate_identity(self, *, gate_pid, gate_uid, gate_start_time):
        self.bound.append((gate_pid, gate_uid, gate_start_time))


class FakeIdentityResolver:
    def __init__(self):
        self.expected_container_ids = []

    def __call__(self, pid):
        return self.resolve_identity(pid)[0]

    def resolve_identity(self, pid, *, expected_container_id=None):
        self.expected_container_ids.append(expected_container_id)
        if expected_container_id is not None and not re.fullmatch(r"[0-9a-f]{64}", expected_container_id):
            raise ValueError("invalid expected container ID")
        return (100123, "987654") if pid == 4321 else (-1, "987654")


class LinuxGateProcessIdentityResolverTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.pid = 4321
        self.pid_dir = self.root / str(self.pid)
        self.pid_dir.mkdir()
        self.rootfs = self.root / "rootfs"
        interpreter_dir = self.rootfs / "usr/local/bin"
        interpreter_dir.mkdir(parents=True)
        interpreter = interpreter_dir / "python3.11"
        interpreter.write_bytes(b"trusted interpreter fixture")
        interpreter.chmod(0o755)
        (interpreter_dir / "python").symlink_to("python3.11")
        gate_script = interpreter_dir / "yuki-execution-gate"
        gate_script.write_text("#!/usr/local/bin/python\n")
        gate_script.chmod(0o555)
        (self.pid_dir / "root").symlink_to(self.rootfs, target_is_directory=True)
        (self.pid_dir / "exe").symlink_to(interpreter)
        self.argv = [
            "/usr/local/bin/python", "/usr/local/bin/yuki-execution-gate",
            "--socket", "/run/yuki-gate/authorization.sock",
        ]
        self.write_process()
        (self.pid_dir / "cgroup").write_text(
            "0::/system.slice/docker-" + ("a" * 64) + ".scope\n",
            encoding="ascii",
        )

    def tearDown(self):
        self.temp.cleanup()

    def write_process(self, *, argv=None, uid="100123"):
        self.argv = list(argv or self.argv)
        suffix = ["S"] + ["0"] * 18 + ["987654"]
        (self.pid_dir / "stat").write_text(
            f"{self.pid} (yuki gate) " + " ".join(suffix), encoding="ascii"
        )
        (self.pid_dir / "cmdline").write_bytes(
            b"\x00".join(item.encode() for item in self.argv) + b"\x00"
        )
        (self.pid_dir / "status").write_text(
            f"Name:\tyuki-gate\nUid:\t{uid}\t{uid}\t{uid}\t{uid}\n",
            encoding="ascii",
        )

    def test_resolves_only_when_cgroup_matches_expected_docker_id(self):
        resolver = LinuxGateProcessIdentityResolver(proc_root=str(self.root))
        self.assertEqual(
            resolver.resolve_identity(self.pid, expected_container_id="a" * 64),
            (100123, "987654"),
        )

    def test_resolves_supported_cgroupfs_container_path(self):
        resolver = LinuxGateProcessIdentityResolver(proc_root=str(self.root))
        container_id = "a" * 64
        (self.pid_dir / "cgroup").write_text(
            f"1:name=systemd:/docker/{container_id}\\n",
            encoding="ascii",
        )
        self.assertEqual(
            resolver.resolve_identity(self.pid, expected_container_id=container_id),
            (100123, "987654"),
        )

    def test_rejects_missing_or_mismatched_container_cgroup(self):
        resolver = LinuxGateProcessIdentityResolver(proc_root=str(self.root))
        (self.pid_dir / "cgroup").write_text(
            "0::/system.slice/docker-" + ("b" * 64) + ".scope\n",
            encoding="ascii",
        )
        with self.assertRaisesRegex(ExecutionGateIdentityError, "expected Docker container"):
            resolver.resolve_identity(self.pid, expected_container_id="a" * 64)
        (self.pid_dir / "cgroup").unlink()
        with self.assertRaises(ExecutionGateIdentityError):
            resolver.resolve_identity(self.pid, expected_container_id="a" * 64)

    def test_rejects_container_id_in_unrecognized_or_nested_cgroup_path(self):
        resolver = LinuxGateProcessIdentityResolver(proc_root=str(self.root))
        container_id = "a" * 64
        for path in (
            f"/untrusted/{container_id}",
            f"/system.slice/untrusted/docker-{container_id}.scope",
            f"/docker/{container_id}/nested",
        ):
            with self.subTest(path=path):
                (self.pid_dir / "cgroup").write_text(
                    "0::" + path + "\n", encoding="ascii",
                )
                with self.assertRaisesRegex(
                    ExecutionGateIdentityError, "expected Docker container",
                ):
                    resolver.resolve_identity(
                        self.pid, expected_container_id=container_id,
                    )

    def test_rejects_invalid_expected_container_id(self):
        resolver = LinuxGateProcessIdentityResolver(proc_root=str(self.root))
        with self.assertRaises(ValueError):
            resolver.resolve_identity(self.pid, expected_container_id="short")

    def test_resolves_host_visible_effective_uid_for_exact_gate_argv(self):
        resolver = LinuxGateProcessIdentityResolver(proc_root=str(self.root))
        self.assertEqual(resolver(self.pid), 100123)

    def test_rejects_other_process_even_with_valid_uid(self):
        self.write_process(argv=["/usr/bin/python", "/usr/local/bin/yuki-execution-gate"])
        resolver = LinuxGateProcessIdentityResolver(proc_root=str(self.root))
        with self.assertRaises(ExecutionGateIdentityError):
            resolver(self.pid)

    def test_rejects_wrong_script_even_with_trusted_interpreter(self):
        self.write_process(argv=["/usr/local/bin/python", "/tmp/untrusted.py"])
        resolver = LinuxGateProcessIdentityResolver(proc_root=str(self.root))
        with self.assertRaisesRegex(ExecutionGateIdentityError, "configured gate script"):
            resolver(self.pid)

    def test_rejects_writable_packaged_interpreter(self):
        (self.rootfs / "usr/local/bin/python3.11").chmod(0o777)
        resolver = LinuxGateProcessIdentityResolver(proc_root=str(self.root))
        with self.assertRaisesRegex(ExecutionGateIdentityError, "permissions or ownership are unsafe"):
            resolver(self.pid)

    def test_rejects_process_owned_packaged_interpreter(self):
        interpreter = self.rootfs / "usr/local/bin/python3.11"
        self.write_process(uid=str(interpreter.stat().st_uid))
        resolver = LinuxGateProcessIdentityResolver(proc_root=str(self.root))
        with self.assertRaisesRegex(ExecutionGateIdentityError, "permissions or ownership are unsafe"):
            resolver(self.pid)

    def test_rejects_writable_packaged_gate_script(self):
        (self.rootfs / "usr/local/bin/yuki-execution-gate").chmod(0o777)
        resolver = LinuxGateProcessIdentityResolver(proc_root=str(self.root))
        with self.assertRaisesRegex(ExecutionGateIdentityError, "permissions or ownership"):
            resolver(self.pid)

    def test_rejects_interpreter_not_matching_container_rootfs(self):
        impostor = self.root / "impostor-python"
        impostor.write_bytes(b"not the packaged interpreter")
        impostor.chmod(0o755)
        (self.pid_dir / "exe").unlink()
        (self.pid_dir / "exe").symlink_to(impostor)
        resolver = LinuxGateProcessIdentityResolver(proc_root=str(self.root))
        with self.assertRaisesRegex(ExecutionGateIdentityError, "does not match"):
            resolver(self.pid)

    def test_rejects_inconsistent_uid_credentials(self):
        (self.pid_dir / "status").write_text(
            "Name:\tyuki-gate\nUid:\t100123\t100124\t100123\t100123\n",
            encoding="ascii",
        )
        resolver = LinuxGateProcessIdentityResolver(proc_root=str(self.root))
        with self.assertRaises(ExecutionGateIdentityError):
            resolver(self.pid)

    def test_rejects_invalid_pid(self):
        resolver = LinuxGateProcessIdentityResolver(proc_root=str(self.root))
        with self.assertRaises(ValueError):
            resolver(0)

    def test_binder_checks_daemon_identity_and_binds_exact_pid_uid(self):
        listener = FakeListener()
        binder = ExecutionGateIdentityBinder(
            listener=listener, uid_resolver=FakeIdentityResolver(),
        )
        container_id = "a" * 64
        inspected = {"Id": container_id, "State": {"Running": True, "Pid": self.pid}, "RestartCount": 0}
        binder(container_id, self.pid, inspected)
        self.assertEqual(
            binder._identity_binder.uid_resolver.expected_container_ids,
            [container_id],
        )
        self.assertEqual(listener.bound, [(self.pid, 100123, "987654")])
        self.assertEqual(binder.start_time, "987654")
        with self.assertRaises(ExecutionGateIdentityError):
            binder(container_id, self.pid, inspected)

    def test_binder_rejects_boolean_or_nonpositive_host_pid(self):
        for host_pid in (True, False, 0, -1):
            with self.subTest(host_pid=host_pid):
                listener = FakeListener()
                binder = ExecutionGateIdentityBinder(
                    listener=listener, uid_resolver=FakeIdentityResolver(),
                )
                inspected = {
                    "Id": "a" * 64,
                    "State": {"Running": True, "Pid": self.pid},
                    "RestartCount": 0,
                }
                with self.assertRaisesRegex(ExecutionGateIdentityError, "positive integer"):
                    binder("a" * 64, host_pid, inspected)
                self.assertEqual(listener.bound, [])

    def test_binder_rejects_boolean_daemon_pid(self):
        listener = FakeListener()
        binder = ExecutionGateIdentityBinder(
            listener=listener, uid_resolver=FakeIdentityResolver(),
        )
        inspected = {
            "Id": "a" * 64,
            "State": {"Running": True, "Pid": True},
            "RestartCount": 0,
        }
        with self.assertRaisesRegex(ExecutionGateIdentityError, "original running gate"):
            binder("a" * 64, 1, inspected)
        self.assertEqual(listener.bound, [])

    def test_binder_rejects_resolver_without_valid_start_time(self):
        class InvalidStartResolver:
            def resolve_identity(self, _pid, *, expected_container_id=None):
                return 100123, "not-a-start-time"

        listener = FakeListener()
        binder = ExecutionGateIdentityBinder(listener=listener, uid_resolver=InvalidStartResolver())
        with self.assertRaisesRegex(ExecutionGateIdentityError, "start-time"):
            binder(
                "a" * 64, self.pid,
                {"Id": "a" * 64, "State": {"Running": True, "Pid": self.pid}, "RestartCount": 0},
            )
        self.assertEqual(listener.bound, [])

    def test_binder_rejects_uid_only_resolver_without_process_start_time(self):
        listener = FakeListener()
        with self.assertRaisesRegex(TypeError, "resolve_identity"):
            ExecutionGateIdentityBinder(
                listener=listener, uid_resolver=lambda _pid: 100123,
            )
        self.assertEqual(listener.bound, [])

    def test_binder_rejects_missing_or_nonzero_restart_count(self):
        for restart_count in (None, 1):
            with self.subTest(restart_count=restart_count):
                listener = FakeListener()
                binder = ExecutionGateIdentityBinder(
                    listener=listener, uid_resolver=FakeIdentityResolver(),
                )
                inspected = {
                    "Id": "a" * 64,
                    "State": {"Running": True, "Pid": self.pid},
                }
                if restart_count is not None:
                    inspected["RestartCount"] = restart_count
                with self.assertRaisesRegex(ExecutionGateIdentityError, "original running gate"):
                    binder("a" * 64, self.pid, inspected)
                self.assertEqual(listener.bound, [])

    def test_binder_rejects_mismatched_docker_inspection(self):
        listener = FakeListener()
        binder = ExecutionGateIdentityBinder(listener=listener, uid_resolver=FakeIdentityResolver())
        with self.assertRaises(ExecutionGateIdentityError):
            binder("a" * 64, self.pid, {"Id": "b" * 64, "State": {"Running": True, "Pid": self.pid}})
        self.assertEqual(listener.bound, [])


class LinuxGateExecTransitionObserverTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.pid = 7654
        self.pid_dir = self.root / str(self.pid)
        self.pid_dir.mkdir()
        self.write_process(["/usr/local/bin/python", "-m", "task"], uid=100123)

    def tearDown(self):
        self.temp.cleanup()

    def write_process(self, argv, *, uid):
        suffix = ["S"] + ["0"] * 18 + ["123456"]
        (self.pid_dir / "stat").write_text(
            f"{self.pid} (yuki gate) " + " ".join(suffix), encoding="ascii"
        )
        (self.pid_dir / "cmdline").write_bytes(
            b"\x00".join(item.encode() for item in argv) + b"\x00"
        )
        (self.pid_dir / "status").write_text(
            f"Name:\ttask\nUid:\t{uid}\t{uid}\t{uid}\t{uid}\n",
            encoding="ascii",
        )

    def test_exec_observer_rejects_pid_replacement_since_gate_binding(self):
        observer = LinuxGateExecTransitionObserver(proc_root=str(self.root))
        with self.assertRaisesRegex(ExecutionGateIdentityError, "replaced"):
            observer.wait_for_exec(
                gate_pid=self.pid, expected_uid=100123,
                expected_argv=["/usr/local/bin/python", "-m", "task"],
                expected_start_time="999999", timeout_seconds=0.1,
            )

    def test_exec_observer_uses_real_procfs_nul_delimited_argv(self):
        observer = LinuxGateExecTransitionObserver(proc_root=str(self.root))
        self.assertTrue(observer.wait_for_exec(
            gate_pid=self.pid, expected_uid=100123,
            expected_argv=["/usr/local/bin/python", "-m", "task"],
            expected_start_time="123456", timeout_seconds=0.1,
        ))

    def test_confirms_exact_authorized_exec_argv(self):
        observer = LinuxGateExecTransitionObserver(proc_root=str(self.root))
        self.assertTrue(observer.wait_for_exec(
            gate_pid=self.pid, expected_uid=100123,
            expected_argv=["/usr/local/bin/python", "-m", "task"],
            timeout_seconds=0.1,
        ))

    def test_does_not_confirm_different_command(self):
        observer = LinuxGateExecTransitionObserver(proc_root=str(self.root))
        self.assertFalse(observer.wait_for_exec(
            gate_pid=self.pid, expected_uid=100123,
            expected_argv=["/bin/sh", "-c", "untrusted"],
            timeout_seconds=0.05,
        ))

    def test_rejects_uid_change(self):
        self.write_process(["/usr/local/bin/python", "-m", "task"], uid=100124)
        observer = LinuxGateExecTransitionObserver(proc_root=str(self.root))
        with self.assertRaises(ExecutionGateIdentityError):
            observer.wait_for_exec(
                gate_pid=self.pid, expected_uid=100123,
                expected_argv=["/usr/local/bin/python", "-m", "task"],
                timeout_seconds=0.1,
            )

    def test_rejects_unbounded_or_invalid_inputs(self):
        observer = LinuxGateExecTransitionObserver(proc_root=str(self.root))
        with self.assertRaises(ValueError):
            observer.wait_for_exec(
                gate_pid=self.pid, expected_uid=100123, expected_argv=[],
            )
        with self.assertRaises(ValueError):
            observer.wait_for_exec(
                gate_pid=self.pid, expected_uid=100123,
                expected_argv=["/bin/true"], timeout_seconds=20,
            )

        with self.assertRaisesRegex(ValueError, "invalid argument"):
            observer.wait_for_exec(
                gate_pid=self.pid, expected_uid=100123,
                expected_argv=["/bin/true", "bad\x00argument"],
                timeout_seconds=0.1,
            )


if __name__ == "__main__":
    unittest.main()
