import json
import multiprocessing
import os
import stat
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch

from core.device_agent_client import DeviceAgentClient, discover_capabilities


def _allocate_sequence(path, output):
    client = DeviceAgentClient(
        "https://device.example.test", "x" * 32, sequence_path=path,
    )
    output.put(client._next_sequence())


class _Response:
    def __init__(self, value):
        self.value = json.dumps(value).encode()
        self.closed = False

    def read(self, limit=-1):
        return self.value[:limit]

    def close(self):
        self.closed = True


class DeviceAgentClientTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.sequence = Path(self.temp.name) / "sequence"

    def client(self, *, opener=None, endpoint="https://yuki.example.test"):
        if opener is None:
            return DeviceAgentClient(
                endpoint, "x" * 32, sequence_path=self.sequence,
            )
        with patch("core.device_agent_client.urllib.request.build_opener", return_value=opener):
            return DeviceAgentClient(
                endpoint, "x" * 32, sequence_path=self.sequence,
            )

    def test_endpoint_requires_tls_except_loopback(self):
        with self.assertRaisesRegex(ValueError, "HTTPS"):
            self.client(endpoint="http://remote.example")
        local = self.client(endpoint="http://127.0.0.1:8000")
        self.assertTrue(local.endpoint.startswith("http://"))
        ipv6 = self.client(endpoint="http://[::1]:8000")
        self.assertTrue(ipv6.endpoint.startswith("http://"))

    def test_device_credential_must_be_urlsafe_bearer_token(self):
        for token in ("short", "x" * 20 + "\\n", "x" * 19 + " "):
            with self.subTest(token=repr(token)):
                with self.assertRaisesRegex(ValueError, "invalid device credential"):
                    DeviceAgentClient(
                        "https://yuki.example.test", token,
                        sequence_path=self.sequence,
                    )

    def test_endpoint_rejects_userinfo_query_fragment_and_bad_forms(self):
        invalid = (
            "https://user:password@example.test",
            "https://user@example.test",
            "https://example.test?token=secret",
            "https://example.test#fragment",
            "https:///missing-host",
            "ftp://example.test",
            "https://example.test:99999",
        )
        for endpoint in invalid:
            with self.subTest(endpoint=endpoint):
                with self.assertRaises(ValueError):
                    self.client(endpoint=endpoint)

    def test_heartbeat_posts_bearer_and_increments_persistent_sequence(self):
        opener = Mock()
        opener.open.side_effect = [_Response({"sequence": 1}), _Response({"sequence": 2})]
        client = self.client(opener=opener)
        self.assertEqual(client.send_heartbeat({"os": "Linux"})["sequence"], 1)
        self.assertEqual(client.send_heartbeat({"os": "Linux"})["sequence"], 2)
        request = opener.open.call_args_list[0].args[0]
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.get_header("Authorization"), "Bearer " + "x" * 32)
        self.assertEqual(self.sequence.read_text(), "2")

    def test_bad_acknowledgement_is_rejected(self):
        opener = Mock()
        opener.open.return_value = _Response({"sequence": 99})
        with self.assertRaisesRegex(RuntimeError, "acknowledgement"):
            self.client(opener=opener).send_heartbeat({})

    def test_corrupt_sequence_fails_closed(self):
        self.sequence.write_text("not-a-number")
        with self.assertRaisesRegex(RuntimeError, "unreadable"):
            self.client().send_heartbeat({})

    def test_missing_sequence_after_initialization_fails_closed(self):
        client = self.client()
        self.assertEqual(client._next_sequence(), 1)
        self.sequence.unlink()
        with self.assertRaisesRegex(RuntimeError, "missing"):
            client._next_sequence()

    def test_payload_and_status_are_bounded(self):
        client = self.client()
        with self.assertRaisesRegex(ValueError, "invalid status"):
            client.send_heartbeat({}, status="execute")
        with self.assertRaisesRegex(ValueError, "too large"):
            client.send_heartbeat({"os": "x" * 16000})
        with self.assertRaisesRegex(ValueError, "capabilities"):
            client.send_heartbeat([])

    def test_unique_temporary_files_and_stale_temps_do_not_corrupt_state(self):
        self.assertEqual(self.client()._next_sequence(), 1)
        (Path(self.temp.name) / "sequence.orphaned.tmp").write_text("999999")
        self.assertEqual(self.client()._next_sequence(), 2)
        self.assertEqual(self.sequence.read_text(encoding="ascii"), "2")

    def test_sequence_files_are_private_on_posix(self):
        if os.name != "posix":
            self.skipTest("POSIX file mode contract")
        self.client()._next_sequence()
        self.assertEqual(stat.S_IMODE(self.sequence.stat().st_mode), 0o600)
        self.assertEqual(
            stat.S_IMODE(self.sequence.with_name("sequence.lock").stat().st_mode),
            0o600,
        )

    def test_symlinked_sequence_state_is_rejected_on_posix(self):
        if os.name != "posix":
            self.skipTest("POSIX symlink contract")
        target = Path(self.temp.name) / "target"
        target.write_text("100")
        self.sequence.symlink_to(target)
        with self.assertRaisesRegex(RuntimeError, "not a regular file"):
            self.client()._next_sequence()

    def test_symlinked_lock_file_is_rejected_on_posix(self):
        if os.name != "posix":
            self.skipTest("POSIX symlink contract")
        target = Path(self.temp.name) / "lock-target"
        target.write_text("lock")
        self.sequence.with_name("sequence.lock").symlink_to(target)
        with self.assertRaisesRegex(RuntimeError, "lock is unavailable"):
            self.client()._next_sequence()

    def test_multiple_processes_allocate_unique_monotonic_sequences(self):
        context = multiprocessing.get_context("spawn")
        output = context.Queue()
        count = 8
        processes = [
            context.Process(target=_allocate_sequence, args=(str(self.sequence), output))
            for _ in range(count)
        ]
        for process in processes:
            process.start()
        for process in processes:
            process.join(30)
        for process in processes:
            self.assertEqual(process.exitcode, 0)
        values = [output.get(timeout=5) for _ in range(count)]
        self.assertEqual(sorted(values), list(range(1, count + 1)))
        self.assertEqual(int(self.sequence.read_text(encoding="ascii")), count)

    def test_redirects_are_rejected_without_following_any_location(self):
        requests = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                requests.append((self.path, self.headers.get("Authorization")))
                self.send_response(302)
                self.send_header("Location", "http://127.0.0.1:1/steal")
                self.end_headers()

            def log_message(self, *_):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            endpoint = f"http://127.0.0.1:{server.server_port}"
            client = self.client(endpoint=endpoint)
            with self.assertRaisesRegex(RuntimeError, "redirect rejected"):
                client.send_heartbeat({"os": "Linux"})
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0][1], "Bearer " + "x" * 32)

    def test_same_origin_redirect_is_also_rejected(self):
        calls = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                calls.append(self.path)
                self.send_response(307)
                self.send_header("Location", self.path)
                self.end_headers()

            def log_message(self, *_):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            client = self.client(endpoint=f"http://127.0.0.1:{server.server_port}")
            with self.assertRaisesRegex(RuntimeError, "redirect rejected"):
                client.send_heartbeat({})
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
        self.assertEqual(len(calls), 1)

    def test_discovery_reports_only_bounded_host_metadata(self):
        caps = discover_capabilities()
        self.assertIn("os", caps)
        self.assertIn("architecture", caps)
        self.assertIn("cpu_cores", caps)
        self.assertLessEqual(len(json.dumps(caps)), 12000)
        self.assertNotIn("hostname", caps)
        self.assertNotIn("username", caps)


if __name__ == "__main__":
    unittest.main()
