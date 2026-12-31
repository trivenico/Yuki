import json
import os
import secrets
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from core.device_agent_client import DeviceAgentClient, discover_capabilities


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
        self.opener = Mock()
        self.client = DeviceAgentClient(
            "https://yuki.example.test", "x" * 32,
            sequence_path=self.sequence, opener=self.opener,
        )

    def test_standalone_main_uses_native_vault_and_ignores_environment_token(self):
        from core.device_agent_client import main
        token = "x" * 32
        with patch.dict(os.environ, {
            "YUKI_DEVICE_ENDPOINT": "https://yuki.example.test",
            "YUKI_DEVICE_TOKEN": "environment-token-must-not-be-used",
        }, clear=True), \
             patch("core.config.load_config", return_value={"workspace": None}), \
             patch("core.local_owner_identity.load_or_create_local_owner_id", return_value="local-owner"), \
             patch("core.device_credential_store.DeviceCredentialStore") as store_type, \
             patch("core.device_agent_client.DeviceAgentClient") as client_type:
            store_type.return_value.get_token.return_value = token
            result = main(["--device-id", "device-123", "--once"])
        self.assertEqual(result, 0)
        store_type.assert_called_once_with("local-owner")
        store_type.return_value.get_token.assert_called_once_with("device-123")
        client_type.assert_called_once()
        client_type.return_value.run.assert_called_once_with(interval_seconds=30, once=True)

    def test_standalone_main_requires_device_id(self):
        from core.device_agent_client import main
        with patch("core.device_agent_client.argparse.ArgumentParser.error", side_effect=ValueError("parser error")):
            with self.assertRaisesRegex(ValueError, "parser error"):
                main([])

    def test_endpoint_requires_tls_except_loopback(self):
        with self.assertRaisesRegex(ValueError, "HTTPS"):
            DeviceAgentClient("http://remote.example", "x" * 32, sequence_path=self.sequence)
        local = DeviceAgentClient("http://127.0.0.1:8000", "x" * 32, sequence_path=self.sequence)
        self.assertTrue(local.endpoint.startswith("http://"))

    def test_device_credential_accepts_only_url_safe_bearer_tokens(self):
        for token in ("x" * 19, "x" * 257, "token with spaces and enough length",
                      "x" * 31 + "\n", "é" * 32, "x" * 31 + "/"):
            with self.subTest(token=repr(token)):
                with self.assertRaisesRegex(ValueError, "invalid device credential"):
                    DeviceAgentClient(
                        "https://yuki.example.test", token,
                        sequence_path=self.sequence,
                    )
        valid = DeviceAgentClient(
            "https://yuki.example.test", "Abcdefghijklmnopqrstuvwxyz_0123456789-",
            sequence_path=self.sequence,
        )
        self.assertEqual(valid.token, "Abcdefghijklmnopqrstuvwxyz_0123456789-")

    def test_pairing_service_url_safe_token_format_is_accepted(self):
        token = secrets.token_urlsafe(32)
        client = DeviceAgentClient(
            "https://yuki.example.test", token,
            sequence_path=self.sequence,
        )
        self.assertEqual(client.token, token)

    def test_endpoint_rejects_embedded_credentials_and_malformed_authority(self):
        invalid_endpoints = (
            "https://user:password@yuki.example.test",
            "https://user@yuki.example.test",
            "https:///missing-host",
            "https://yuki.example.test:99999",
            "https://yuki.example.test/path with spaces",
        )
        for endpoint in invalid_endpoints:
            with self.subTest(endpoint=endpoint):
                with self.assertRaisesRegex(ValueError, "invalid device endpoint"):
                    DeviceAgentClient(
                        endpoint, "x" * 32, sequence_path=self.sequence,
                    )

    def test_heartbeat_posts_bearer_and_increments_persistent_sequence(self):
        self.opener.open.side_effect = [
            _Response({"heartbeat": {"sequence": 1}}), _Response({"heartbeat": {"sequence": 2}})
        ]
        self.assertEqual(self.client.send_heartbeat({"os": "Linux"})["sequence"], 1)
        self.assertEqual(self.client.send_heartbeat({"os": "Linux"})["sequence"], 2)
        request = self.opener.open.call_args_list[0].args[0]
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.get_header("Authorization"), "Bearer " + "x" * 32)
        self.assertEqual(self.sequence.read_text(), "2")

    def test_bad_acknowledgement_is_rejected(self):
        self.opener.open.return_value = _Response({"heartbeat": {"sequence": 99}})
        with self.assertRaisesRegex(RuntimeError, "acknowledgement"):
            self.client.send_heartbeat({})

    def test_corrupt_sequence_fails_closed(self):
        self.sequence.write_text("not-a-number")
        with self.assertRaisesRegex(RuntimeError, "unreadable"):
            self.client.send_heartbeat({})

    @unittest.skipUnless(hasattr(os, "symlink"), "symlinks unavailable")
    def test_sequence_file_rejects_symlink_redirection(self):
        target = Path(self.temp.name) / "unrelated"
        target.write_text("7")
        try:
            self.sequence.symlink_to(target)
        except (OSError, NotImplementedError) as exc:
            self.skipTest("symlink creation is unavailable: " + str(exc))
        with self.assertRaisesRegex(RuntimeError, "unavailable"):
            self.client._next_sequence()
        self.assertEqual(target.read_text(), "7")

    def test_sequence_file_rejects_non_regular_file(self):
        directory = Path(self.temp.name) / "sequence-directory"
        directory.mkdir()
        client = DeviceAgentClient(
            "https://yuki.example.test", "x" * 32,
            sequence_path=directory, opener=Mock(),
        )
        with self.assertRaisesRegex(RuntimeError, "unavailable"):
            client._next_sequence()

    @unittest.skipIf(os.name == "nt", "POSIX mode bits are not portable to Windows")
    def test_sequence_file_permissions_are_restricted_on_every_update(self):
        self.sequence.write_text("0")
        self.sequence.chmod(0o666)
        self.assertEqual(self.client._next_sequence(), 1)
        self.assertEqual(stat.S_IMODE(self.sequence.stat().st_mode), 0o600)

    def test_payload_and_status_are_bounded(self):
        with self.assertRaisesRegex(ValueError, "invalid status"):
            self.client.send_heartbeat({}, status="execute")
        with self.assertRaisesRegex(ValueError, "too large"):
            self.client.send_heartbeat({"os": "x" * 16000})

    def test_sequence_updates_are_serialized_across_client_instances(self):
        from concurrent.futures import ThreadPoolExecutor
        clients = [
            DeviceAgentClient(
                "https://yuki.example.test", "x" * 32,
                sequence_path=self.sequence, opener=Mock(),
            )
            for _ in range(12)
        ]
        with ThreadPoolExecutor(max_workers=12) as pool:
            values = list(pool.map(lambda client: client._next_sequence(), clients))
        self.assertEqual(sorted(values), list(range(1, 13)))
        self.assertEqual(self.sequence.read_text(), "12")

    def test_discovery_distinguishes_host_inventory_from_effective_limits(self):
        from unittest.mock import patch

        with patch("core.device_agent_client._host_memory_bytes", return_value=(16 * 1024**3, 8 * 1024**3)), \
             patch("core.device_agent_client._memory_bytes", return_value=(2 * 1024**3, 1 * 1024**3)), \
             patch("core.device_agent_client._effective_cpu_cores", return_value=1), \
             patch("core.device_agent_client._effective_cpu_millicores", return_value=1500), \
             patch("core.device_agent_client.os.cpu_count", return_value=8):
            caps = discover_capabilities()

        self.assertEqual(caps["host_ram_total_bytes"], 16 * 1024**3)
        self.assertEqual(caps["host_ram_available_bytes"], 8 * 1024**3)
        self.assertEqual(caps["effective_ram_limit_bytes"], 2 * 1024**3)
        self.assertEqual(caps["effective_ram_available_bytes"], 1 * 1024**3)
        self.assertEqual(caps["host_cpu_cores"], 8)
        self.assertEqual(caps["host_cpu_millicores"], 8000)
        self.assertEqual(caps["effective_cpu_millicores"], 1500)
        self.assertEqual(caps["cpu_millicores"], 1500)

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
