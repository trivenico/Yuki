"""Tests for authenticated Docker Unix-socket peer identity; authored, not run."""
import os
import socket
import sys
import tempfile
import threading
import unittest

from core.sandbox_docker_peer import (
    DockerPeerAuthenticationError,
    connect_authenticated_docker_peer,
)


class DockerPeerAuthenticationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.socket_path = os.path.join(self.temporary.name, "peer.sock")
        self.listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.listener.bind(self.socket_path)
        self.listener.listen(1)
        self.accepted = threading.Event()
        self.server = threading.Thread(target=self._accept_once, daemon=True)
        self.server.start()

    def tearDown(self):
        self.listener.close()
        self.temporary.cleanup()

    def _accept_once(self):
        try:
            connection, _ = self.listener.accept()
            self.accepted.set()
            connection.close()
        except OSError:
            pass

    def test_binds_identity_to_actual_connected_peer(self):
        connection, identity = connect_authenticated_docker_peer(
            socket_path=self.socket_path,
            expected_peer_uid=os.getuid(),
            expected_peer_gid=os.getgid(),
            expected_executable_path=os.path.realpath(sys.executable),
        )
        try:
            self.assertEqual(identity.pid, os.getpid())
            self.assertEqual(identity.uid, os.getuid())
            self.assertEqual(identity.gid, os.getgid())
            self.assertEqual(identity.executable_path, os.path.realpath(sys.executable))
            self.assertEqual(len(identity.executable_sha256), 64)
            self.assertTrue(self.accepted.wait(1))
        finally:
            connection.close()

    def test_rejects_wrong_expected_uid(self):
        with self.assertRaisesRegex(DockerPeerAuthenticationError, "credentials_mismatch"):
            connect_authenticated_docker_peer(
                socket_path=self.socket_path,
                expected_peer_uid=os.getuid() + 1,
                expected_peer_gid=None,
                expected_executable_path=os.path.realpath(sys.executable),
            )

    def test_rejects_non_socket_path(self):
        path = os.path.join(self.temporary.name, "regular")
        with open(path, "w", encoding="utf-8") as stream:
            stream.write("not a socket")
        with self.assertRaisesRegex(DockerPeerAuthenticationError, "path_not_socket"):
            connect_authenticated_docker_peer(
                socket_path=path,
                expected_peer_uid=os.getuid(),
                expected_peer_gid=None,
                expected_executable_path=os.path.realpath(sys.executable),
            )

    def test_rejects_invalid_trusted_configuration(self):
        with self.assertRaisesRegex(DockerPeerAuthenticationError, "expected_executable_invalid"):
            connect_authenticated_docker_peer(
                socket_path=self.socket_path,
                expected_peer_uid=os.getuid(),
                expected_peer_gid=None,
                expected_executable_path="python",
            )


if __name__ == "__main__":
    unittest.main()
