import os
import socket
import struct
import tempfile
import threading
import unittest
from pathlib import Path

from core.host_runtime_inventory import RuntimeInventoryError
from core.host_runtime_inventory_worker_client import UnixSocketInventoryWorkerClient
from core.host_runtime_inventory_worker_protocol import (
    decode_frame, encode_response,
)


class UnixSocketInventoryWorkerClientTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.socket_path = str(Path(self.directory.name) / "reader.sock")
        self.listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.listener.bind(self.socket_path)
        os.chmod(self.socket_path, 0o600)
        self.listener.listen(1)
        self.listener.settimeout(2)

    def tearDown(self):
        self.listener.close()
        self.directory.cleanup()

    @staticmethod
    def _read_request(connection):
        header = connection.recv(4)
        if len(header) != 4:
            raise AssertionError("missing request header")
        length = struct.unpack("!I", header)[0]
        body = bytearray()
        while len(body) < length:
            part = connection.recv(length - len(body))
            if not part:
                raise AssertionError("truncated request")
            body.extend(part)
        return decode_frame(header + bytes(body))

    def test_round_trips_request_and_correlated_response(self):
        errors = []

        def serve():
            try:
                connection, _ = self.listener.accept()
                with connection:
                    request = self._read_request(connection)
                    response = encode_response(
                        request_id=request["request_id"],
                        runtime_versions={"python": "3.12"},
                        installed_dependencies={"requests": "2.32"},
                    )
                    connection.sendall(response)
            except Exception as exc:
                errors.append(exc)

        thread = threading.Thread(target=serve)
        thread.start()
        client = UnixSocketInventoryWorkerClient(
            socket_path=self.socket_path, expected_worker_uid=os.getuid(),
        )
        result = client(
            "task-1", "worker-1", "a" * 64,
            "python@sha256:" + "b" * 64, "spec-1",
        )
        thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(result["runtime_versions"]["python"], "3.12")

    def test_rejects_unexpected_worker_uid(self):
        client = UnixSocketInventoryWorkerClient(
            socket_path=self.socket_path, expected_worker_uid=os.getuid() + 1,
        )
        errors = []

        def serve():
            try:
                connection, _ = self.listener.accept()
                with connection:
                    connection.recv(1)
            except Exception as exc:
                errors.append(exc)

        thread = threading.Thread(target=serve)
        thread.start()
        with self.assertRaises(RuntimeInventoryError):
            client(
                "task-1", "worker-1", "a" * 64,
                "python@sha256:" + "b" * 64, "spec-1",
            )
        thread.join(2)
        self.assertFalse(thread.is_alive())

    def test_rejects_world_accessible_socket(self):
        os.chmod(self.socket_path, 0o666)
        with self.assertRaises(ValueError):
            UnixSocketInventoryWorkerClient(
                socket_path=self.socket_path, expected_worker_uid=os.getuid(),
            )


if __name__ == "__main__":
    unittest.main()
