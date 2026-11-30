import errno
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path



@unittest.skipUnless(
    os.name == "posix" and hasattr(socket, "SO_PEERCRED") and os.geteuid() == 0,
    "requires Linux SO_PEERCRED and root to exercise distinct service UIDs",
)
class InventoryReaderDistinctUidIntegrationTests(unittest.TestCase):
    def test_distinct_reader_uid_and_agent_uid_authenticate_over_real_socket(self):
        reader_uid = 65534
        reader_gid = 65534
        agent_uid = 65533
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            os.chown(directory, reader_uid, reader_gid)
            os.chmod(directory, 0o750)
            socket_path = str(directory / "reader.sock")
            script = """
import signal
from core.host_runtime_inventory_reader_service import InventoryReaderUnixService

service = InventoryReaderUnixService(
    collector=lambda task, worker, container, image, spec: {
        "runtime_versions": {"python": "3.12"},
        "installed_dependencies": {"requests": "2.32"},
    },
    socket_path=SOCKET_PATH,
    service_uid=READER_UID,
    socket_gid=READER_GID,
    expected_agent_uid=AGENT_UID,
    socket_mode=0o660,
    timeout_seconds=2.0,
)
service.start()
signal.signal(signal.SIGTERM, lambda *_: service.close())
service.serve_forever()
"""
            script = script.replace("SOCKET_PATH", repr(socket_path))
            script = script.replace("READER_UID", str(reader_uid))
            script = script.replace("READER_GID", str(reader_gid))
            script = script.replace("AGENT_UID", str(agent_uid))

            def drop_reader_privileges():
                os.setgroups([reader_gid])
                os.setgid(reader_gid)
                os.setuid(reader_uid)

            def drop_agent_privileges():
                os.setgroups([reader_gid])
                os.setgid(reader_gid)
                os.setuid(agent_uid)

            process = subprocess.Popen(
                [sys.executable, "-c", script],
                cwd=os.getcwd(),
                env={**os.environ, "PYTHONPATH": os.getcwd()},
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
                preexec_fn=drop_reader_privileges,
            )
            try:
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    if process.poll() is not None:
                        stderr = process.stderr.read() if process.stderr else ""
                        self.fail(f"reader subprocess exited early: {stderr}")
                    if Path(socket_path).exists():
                        probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                        try:
                            probe.settimeout(0.2)
                            probe.connect(socket_path)
                            break
                        except OSError as exc:
                            if exc.errno not in {errno.ENOENT, errno.ECONNREFUSED, errno.EAGAIN}:
                                raise
                        finally:
                            probe.close()
                    time.sleep(0.05)
                else:
                    self.fail("reader socket did not become ready")
                client_script = (
                    "import json; "
                    "from core.host_runtime_inventory_worker_client import UnixSocketInventoryWorkerClient; "
                    "client=UnixSocketInventoryWorkerClient(socket_path="
                    + repr(socket_path)
                    + ", expected_worker_uid="
                    + str(reader_uid)
                    + ", timeout_seconds=2.0); "
                    "result=client('task-distinct-uid','worker-distinct-uid','"
                    + "a" * 64
                    + "','python@sha256:"
                    + "b" * 64
                    + "','spec-distinct-uid'); "
                    "print(json.dumps(result, sort_keys=True))"
                )
                client_process = subprocess.run(
                    [sys.executable, "-c", client_script],
                    cwd=os.getcwd(),
                    env={**os.environ, "PYTHONPATH": os.getcwd()},
                    capture_output=True,
                    text=True,
                    timeout=5,
                    preexec_fn=drop_agent_privileges,
                )
                self.assertEqual(client_process.returncode, 0, client_process.stderr)
                self.assertEqual(client_process.stdout.strip(),
                    '{"installed_dependencies": {"requests": "2.32"}, "runtime_versions": {"python": "3.12"}}')
            finally:
                process.terminate()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=3)
                if process.stderr:
                    process.stderr.close()


if __name__ == "__main__":
    unittest.main()
