import os
import stat
import pickle
import subprocess
import sys
import socket
import tempfile
import time
import threading
import unittest
from pathlib import Path

from core.host_runtime_inventory import RuntimeInventoryError
from core.host_runtime_inventory_reader_service import InventoryReaderUnixService
from core.host_runtime_inventory_reader_factory import build_collector
from core.host_runtime_inventory_spawn import SpawnedRuntimeInventoryCollector
from core.host_runtime_inventory_worker_client import UnixSocketInventoryWorkerClient


def _slow_inventory_collector(*args):
    time.sleep(2.0)
    return {"runtime_versions": {"python": "3.12"}, "installed_dependencies": {}}


def _marked_slow_inventory_collector(*args):
    Path(os.environ["YUKI_TEST_INVENTORY_MARKER"]).write_text("started", encoding="ascii")
    time.sleep(2.0)
    return {"runtime_versions": {}, "installed_dependencies": {}}


def _collector_that_leaves_a_helper(task_id, *args):
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    Path(task_id).write_text(str(child.pid), encoding="ascii")
    return {"runtime_versions": {"python": "3.12"}, "installed_dependencies": {}}


def _collector_exits_after_leaving_a_helper(task_id, *args):
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    Path(task_id).write_text(str(child.pid), encoding="ascii")
    os._exit(0)


class InventoryReaderUnixServiceTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.socket_path = str(Path(self.directory.name) / "reader.sock")
        self.service = InventoryReaderUnixService(
            collector=lambda task, worker, container, image, spec: {
                "runtime_versions": {"python": "3.12"},
                "installed_dependencies": {"requests": "2.32"},
            },
            socket_path=self.socket_path,
            service_uid=os.getuid(),
            socket_gid=os.getgid(),
            expected_agent_uid=os.getuid(),
            socket_mode=0o600,
        )
        self.service.start()
        self.thread = threading.Thread(target=self.service.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.service.close()
        self.thread.join(2)
        self.directory.cleanup()

    def test_refuses_to_replace_symlink_socket_endpoint(self):
        self.service.close()
        replacement = Path(self.socket_path + ".target")
        replacement.write_text("do not replace", encoding="ascii")
        Path(self.socket_path).symlink_to(replacement)
        candidate = InventoryReaderUnixService(
            collector=lambda *args: {},
            socket_path=self.socket_path,
            service_uid=os.getuid(),
            socket_gid=os.getgid(),
            expected_agent_uid=os.getuid(),
        )
        with self.assertRaises(RuntimeInventoryError):
            candidate.start()
        self.assertEqual(replacement.read_text(encoding="ascii"), "do not replace")

    def test_recovers_only_an_owned_stale_socket_endpoint(self):
        self.service.close()
        stale = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        stale.bind(self.socket_path)
        stale.close()
        candidate = InventoryReaderUnixService(
            collector=lambda *args: {
                "runtime_versions": {"python": "3.12"},
                "installed_dependencies": {},
            },
            socket_path=self.socket_path,
            service_uid=os.getuid(),
            socket_gid=os.getgid(),
            expected_agent_uid=os.getuid(),
            socket_mode=0o600,
        )
        candidate.start()
        try:
            endpoint = Path(self.socket_path).lstat()
            self.assertTrue(stat.S_ISSOCK(endpoint.st_mode))
            self.assertEqual(endpoint.st_uid, os.getuid())
            self.assertEqual(endpoint.st_mode & 0o777, 0o600)
        finally:
            candidate.close()


    def test_spawned_collector_timeout_kills_and_reaps_child(self):
        isolated = SpawnedRuntimeInventoryCollector(
            _slow_inventory_collector, timeout_seconds=0.2, max_result_bytes=1024,
        )
        started = time.monotonic()
        with self.assertRaises(RuntimeInventoryError):
            isolated("task-timeout", "worker-timeout", "a" * 64,
                     "python@sha256:" + "b" * 64, "spec-timeout")
        self.assertLess(time.monotonic() - started, 1.8)



    def test_close_during_spawned_collection_unblocks_client_and_service(self):
        with tempfile.TemporaryDirectory() as directory:
            socket_path = str(Path(directory) / "reader.sock")
            marker_path = str(Path(directory) / "collector.started")
            isolated = SpawnedRuntimeInventoryCollector(
                _marked_slow_inventory_collector, timeout_seconds=0.3, max_result_bytes=1024,
            )
            service = InventoryReaderUnixService(
                collector=isolated, socket_path=socket_path,
                service_uid=os.getuid(), socket_gid=os.getgid(),
                expected_agent_uid=os.getuid(), socket_mode=0o600,
                timeout_seconds=0.8,
            )
            service.start()
            service_thread = threading.Thread(target=service.serve_forever, daemon=True)
            service_thread.start()
            outcome = []
            previous_marker = os.environ.get("YUKI_TEST_INVENTORY_MARKER")
            os.environ["YUKI_TEST_INVENTORY_MARKER"] = marker_path

            def request():
                client = UnixSocketInventoryWorkerClient(
                    socket_path=socket_path, expected_worker_uid=os.getuid(), timeout_seconds=2.0,
                )
                try:
                    client("task-shutdown", "worker-shutdown", "a" * 64,
                           "python@sha256:" + "b" * 64, "spec-shutdown")
                except RuntimeInventoryError:
                    outcome.append("closed")

            request_thread = threading.Thread(target=request, daemon=True)
            request_thread.start()
            try:
                deadline = time.monotonic() + 2.0
                while time.monotonic() < deadline and not Path(marker_path).exists():
                    time.sleep(0.01)
                self.assertTrue(Path(marker_path).exists(), "collector did not start")
                service.close()
                request_thread.join(1.5)
                service_thread.join(1.5)
                self.assertFalse(request_thread.is_alive(), "client remained blocked after service close")
                self.assertFalse(service_thread.is_alive(), "reader service did not stop after bounded worker timeout")
                self.assertEqual(outcome, ["closed"])
                self.assertFalse(Path(socket_path).exists(), "reader socket was not removed")
            finally:
                service.close()
                request_thread.join(1.0)
                service_thread.join(1.0)
                if previous_marker is None:
                    os.environ.pop("YUKI_TEST_INVENTORY_MARKER", None)
                else:
                    os.environ["YUKI_TEST_INVENTORY_MARKER"] = previous_marker

    def test_successful_collector_cannot_leave_a_helper_process_running(self):
        with tempfile.TemporaryDirectory() as directory:
            pid_file = str(Path(directory) / "helper.pid")
            isolated = SpawnedRuntimeInventoryCollector(
                _collector_that_leaves_a_helper, timeout_seconds=3.0, max_result_bytes=1024,
            )
            result = isolated(pid_file, "worker-helper", "a" * 64,
                             "python@sha256:" + "b" * 64, "spec-helper")
            self.assertEqual(result["runtime_versions"], {"python": "3.12"})
            helper_pid = int(Path(pid_file).read_text(encoding="ascii"))
            deadline = time.monotonic() + 1.0
            while time.monotonic() < deadline:
                try:
                    os.kill(helper_pid, 0)
                except ProcessLookupError:
                    break
                time.sleep(0.02)
            else:
                # A zombie is no longer executing; inspect proc state before failing.
                status = Path(f"/proc/{helper_pid}/stat")
                if status.exists():
                    self.assertEqual(status.read_text(encoding="ascii").split(") ", 1)[1][0], "Z")


    def test_worker_exit_still_kills_remaining_process_group_helpers(self):
        with tempfile.TemporaryDirectory() as directory:
            pid_file = str(Path(directory) / "helper.pid")
            isolated = SpawnedRuntimeInventoryCollector(
                _collector_exits_after_leaving_a_helper, timeout_seconds=3.0, max_result_bytes=1024,
            )
            with self.assertRaises(RuntimeInventoryError):
                isolated(pid_file, "worker-crash", "a" * 64,
                         "python@sha256:" + "b" * 64, "spec-crash")
            helper_pid = int(Path(pid_file).read_text(encoding="ascii"))
            deadline = time.monotonic() + 1.0
            while time.monotonic() < deadline:
                try:
                    os.kill(helper_pid, 0)
                except ProcessLookupError:
                    break
                time.sleep(0.02)
            else:
                status = Path(f"/proc/{helper_pid}/stat")
                self.assertTrue(status.exists(), "helper PID unexpectedly remained uninspectable")
                self.assertEqual(status.read_text(encoding="ascii").split(") ", 1)[1][0], "Z")

    def test_reader_modules_do_not_import_signing_agent_ipc(self):
        script = (
            "import sys; "
            "import core.host_runtime_inventory_reader_cli; "
            "import core.host_runtime_inventory_reader_factory; "
            "assert 'core.host_runtime_inventory_ipc' not in sys.modules"
        )
        result = subprocess.run(
            [sys.executable, "-c", script], capture_output=True, text=True, timeout=5,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_production_reader_factory_is_spawn_picklable_and_bounded(self):
        collector = build_collector()
        pickle.dumps(collector)
        isolated = SpawnedRuntimeInventoryCollector(
            collector, timeout_seconds=4.0, max_result_bytes=24_576,
        )
        self.assertEqual(isolated.timeout_seconds, 4.0)
        self.assertEqual(isolated.max_result_bytes, 24_576)

    def test_authenticates_agent_and_returns_bounded_inventory(self):
        client = UnixSocketInventoryWorkerClient(
            socket_path=self.socket_path, expected_worker_uid=os.getuid(),
        )
        result = client(
            "task-1", "worker-1", "a" * 64,
            "python@sha256:" + "b" * 64, "spec-1",
        )
        self.assertEqual(result, {
            "runtime_versions": {"python": "3.12"},
            "installed_dependencies": {"requests": "2.32"},
        })

    def test_rejects_unconfigured_agent_uid(self):
        self.service.expected_agent_uid = os.getuid() + 1
        client = UnixSocketInventoryWorkerClient(
            socket_path=self.socket_path, expected_worker_uid=os.getuid(),
        )
        with self.assertRaises(RuntimeInventoryError):
            client(
                "task-2", "worker-2", "c" * 64,
                "python@sha256:" + "d" * 64, "spec-2",
            )


    def test_enforces_total_deadline_against_slow_trickled_request_header(self):
        called = threading.Event()
        self.service.collector = lambda *args: called.set() or {
            "runtime_versions": {}, "installed_dependencies": {},
        }
        self.service.timeout_seconds = 0.2
        client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        client.settimeout(1)
        started = time.monotonic()
        client.connect(self.socket_path)
        try:
            for byte in (0, 0, 0, 2):
                try:
                    client.sendall(bytes([byte]))
                except OSError:
                    break
                time.sleep(0.08)
            try:
                self.assertEqual(client.recv(1), b"")
            except ConnectionResetError:
                pass
            self.assertLess(time.monotonic() - started, 0.6)
            self.assertFalse(called.is_set())
        finally:
            client.close()

    def test_collector_failure_returns_no_partial_response(self):
        self.service.collector = lambda *args: (_ for _ in ()).throw(RuntimeError("private detail"))
        client = UnixSocketInventoryWorkerClient(
            socket_path=self.socket_path, expected_worker_uid=os.getuid(),
        )
        with self.assertRaises(RuntimeInventoryError):
            client(
                "task-3", "worker-3", "e" * 64,
                "python@sha256:" + "f" * 64, "spec-3",
            )


if __name__ == "__main__":
    unittest.main()
