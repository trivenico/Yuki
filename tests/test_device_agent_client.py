import json
import tempfile
import threading
import unittest
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from core.device_agent_client import DeviceAgentClient, _NoRedirect


class _Response:
    def __init__(self, body):
        self.body = body
        self.closed = False
    def read(self, limit=-1):
        return self.body[:limit]
    def close(self):
        self.closed = True


class _Opener:
    def __init__(self, body):
        self.body = body
        self.request = None
        self.response = _Response(body)
    def open(self, request, timeout):
        self.request = request
        return self.response


class DeviceAgentClientTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.sequence = Path(self.tmp.name) / "device-sequence"

    def test_sequence_counter_is_atomic_across_threads_and_instances(self):
        clients = [
            DeviceAgentClient(
                "https://yuki.example", "x" * 32,
                sequence_path=self.sequence,
            )
            for _ in range(4)
        ]
        lock = threading.Lock()
        values = []
        def allocate(index):
            value = clients[index % len(clients)]._next_sequence()
            with lock:
                values.append(value)
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(allocate, range(40)))
        self.assertEqual(sorted(values), list(range(1, 41)))
        self.assertEqual(self.sequence.read_text(encoding="ascii"), "40")

    def test_corrupt_sequence_state_fails_closed(self):
        self.sequence.write_text("not-an-integer", encoding="ascii")
        client = DeviceAgentClient("https://yuki.example", "x" * 32, sequence_path=self.sequence)
        with self.assertRaisesRegex(RuntimeError, "refusing unsafe reset"):
            client._next_sequence()

    def test_sequence_disappearing_after_stat_fails_closed(self):
        self.sequence.write_text("5", encoding="ascii")
        client = DeviceAgentClient("https://yuki.example", "x" * 32, sequence_path=self.sequence)
        with patch.object(Path, "read_text", side_effect=FileNotFoundError):
            with self.assertRaisesRegex(RuntimeError, "refusing unsafe reset"):
                client._next_sequence()

    def test_symlink_sequence_state_is_rejected(self):
        target = Path(self.tmp.name) / "target"
        target.write_text("3", encoding="ascii")
        try:
            self.sequence.symlink_to(target)
        except (OSError, NotImplementedError):
            self.skipTest("symlink creation unavailable")
        client = DeviceAgentClient("https://yuki.example", "x" * 32, sequence_path=self.sequence)
        with self.assertRaisesRegex(RuntimeError, "private regular file"):
            client._next_sequence()

    def test_remote_endpoint_requires_https(self):
        with self.assertRaisesRegex(ValueError, "HTTPS"):
            DeviceAgentClient("http://remote.example", "x" * 32, sequence_path=self.sequence)

    def test_default_opener_rejects_redirects(self):
        client = DeviceAgentClient("https://yuki.example", "x" * 32, sequence_path=self.sequence)
        self.assertTrue(any(isinstance(handler, _NoRedirect) for handler in client.opener.handlers))

    def test_heartbeat_sends_bounded_metadata_and_validates_ack(self):
        opener = _Opener(b'{"device_id":"dev_1","sequence":1,"online":true}')
        client = DeviceAgentClient(
            "https://yuki.example", "x" * 32,
            sequence_path=self.sequence, opener=opener,
        )
        result = client.send_heartbeat({
            "os": "Windows", "architecture": "AMD64", "cpu_cores": 8,
        })
        self.assertEqual(result["sequence"], 1)
        self.assertEqual(opener.request.full_url, "https://yuki.example/v1/devices/heartbeat")
        self.assertEqual(opener.request.get_header("Authorization"), "Bearer " + "x" * 32)
        self.assertEqual(json.loads(opener.request.data), {
            "sequence": 1, "status": "idle",
            "capabilities": {"os": "Windows", "architecture": "AMD64", "cpu_cores": 8},
        })
        self.assertTrue(opener.response.closed)

    def test_invalid_ack_is_rejected(self):
        opener = _Opener(b'{"device_id":"dev_1","sequence":99}')
        client = DeviceAgentClient(
            "https://yuki.example", "x" * 32,
            sequence_path=self.sequence, opener=opener,
        )
        with self.assertRaisesRegex(RuntimeError, "invalid heartbeat acknowledgement"):
            client.send_heartbeat({"os": "Windows"})


    def test_claim_task_uses_fixed_authenticated_endpoint_and_validates_lease(self):
        task_id = "a" * 32
        lease = "L" * 40
        body = json.dumps({"task": {
            "task_id": task_id,
            "task_kind": "workspace.inspect",
            "required_capability": "workspace.read",
            "payload": {"workspace_id": "selected"},
            "lease_expires_at": "2026-12-17T12:00:00+00:00",
            "lease_token": lease,
        }}).encode("utf-8")
        opener = _Opener(body)
        client = DeviceAgentClient(
            "https://yuki.example", "x" * 32,
            sequence_path=self.sequence, opener=opener,
        )
        task = client.claim_task()
        self.assertEqual(task["task_id"], task_id)
        self.assertEqual(opener.request.full_url, "https://yuki.example/v1/device-tasks/claim")
        self.assertEqual(opener.request.get_header("Authorization"), "Bearer " + "x" * 32)
        self.assertEqual(json.loads(opener.request.data), {})

    def test_claim_task_rejects_malformed_lease_before_execution(self):
        body = json.dumps({"task": {
            "task_id": "a" * 32,
            "task_kind": "workspace.inspect",
            "required_capability": "workspace.read",
            "payload": {},
            "lease_expires_at": "later",
            "lease_token": "short",
        }}).encode("utf-8")
        client = DeviceAgentClient(
            "https://yuki.example", "x" * 32,
            sequence_path=self.sequence, opener=_Opener(body),
        )
        with self.assertRaisesRegex(RuntimeError, "invalid task lease"):
            client.claim_task()

    def test_complete_task_submits_only_result_or_sanitized_error(self):
        task_id = "b" * 32
        lease = "T" * 40
        opener = _Opener(json.dumps({"task": {
            "task_id": task_id, "status": "succeeded",
        }}).encode("utf-8"))
        client = DeviceAgentClient(
            "https://yuki.example", "x" * 32,
            sequence_path=self.sequence, opener=opener,
        )
        task = client.complete_task(
            task_id, lease, result={"ok": True},
        )
        self.assertEqual(task["status"], "succeeded")
        self.assertEqual(
            opener.request.full_url,
            "https://yuki.example/v1/device-tasks/" + task_id + "/complete",
        )
        self.assertEqual(json.loads(opener.request.data), {
            "lease_token": lease, "result": {"ok": True},
        })
        with self.assertRaisesRegex(ValueError, "exactly_one"):
            client.complete_task(task_id, lease, result={}, error_code="failed")
        with self.assertRaisesRegex(ValueError, "invalid_task_error_code"):
            client.complete_task(task_id, lease, error_code="raw exception: secret")


if __name__ == "__main__":
    unittest.main()
