"""Docker API same-connection transport tests; authored, not executed."""
import json
import socket
import threading
import unittest

from core.sandbox_docker_api import (
    DockerAPITransportError,
    _get_json,
)


class DockerAPITransportTests(unittest.TestCase):
    def exchange(self, response):
        left, right = socket.socketpair()
        def server():
            try:
                request = bytearray()
                while b"\r\n\r\n" not in request:
                    request.extend(right.recv(1))
                right.sendall(response)
            finally:
                right.close()
        thread = threading.Thread(target=server, daemon=True)
        thread.start()
        return left, thread

    def test_reads_bounded_content_length_json_response(self):
        body = json.dumps({"ApiVersion": "1.47", "MinAPIVersion": "1.24"}).encode()
        response = (
            b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
            + f"Content-Length: {len(body)}\r\n".encode()
            + b"Connection: keep-alive\r\n\r\n" + body
        )
        connection, thread = self.exchange(response)
        try:
            self.assertEqual(_get_json(connection, "/version", max_body_bytes=1024), body)
        finally:
            connection.close()
            thread.join(1)

    def test_rejects_mutating_or_unapproved_paths(self):
        left, _ = self.exchange(b"")
        try:
            with self.assertRaisesRegex(DockerAPITransportError, "path_not_allowed"):
                _get_json(left, "/containers/create", max_body_bytes=1024)
        finally:
            left.close()

    def test_rejects_chunked_transfer_encoding(self):
        response = (
            b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
            b"Transfer-Encoding: chunked\r\n\r\n"
        )
        connection, thread = self.exchange(response)
        try:
            with self.assertRaisesRegex(DockerAPITransportError, "transfer_encoding_unsupported"):
                _get_json(connection, "/version", max_body_bytes=1024)
        finally:
            connection.close()
            thread.join(1)

    def test_rejects_missing_or_oversized_content_length(self):
        for headers in (
            b"Content-Type: application/json\r\n",
            b"Content-Type: application/json\r\nContent-Length: 2048\r\n",
        ):
            response = b"HTTP/1.1 200 OK\r\n" + headers + b"\r\n"
            connection, thread = self.exchange(response)
            try:
                with self.assertRaises(DockerAPITransportError):
                    _get_json(connection, "/version", max_body_bytes=1024)
            finally:
                connection.close()
                thread.join(1)


if __name__ == "__main__":
    unittest.main()
