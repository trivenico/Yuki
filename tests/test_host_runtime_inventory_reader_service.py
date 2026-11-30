import os
import pickle
import subprocess
import sys
import socket
import tempfile
import threading
import unittest
from pathlib import Path

from core.host_runtime_inventory import RuntimeInventoryError
from core.host_runtime_inventory_reader_service import InventoryReaderUnixService
from core.host_runtime_inventory_reader_factory import build_collector
from core.host_runtime_inventory_spawn import SpawnedRuntimeInventoryCollector
from core.host_runtime_inventory_worker_client import UnixSocketInventoryWorkerClient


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
