"""Security and contract tests for the HTTPS remote owner control-plane client."""
import json
import unittest

from ui.desktop.remote import RemoteYukiOwnerClient, RemoteYukiError
from ui.desktop.remote_credentials import RemoteDeviceCredentialStore


class RemoteYukiOwnerClientTests(unittest.TestCase):
    def setUp(self):
        self.calls = []

        def transport(method, url, headers, body, timeout):
            self.calls.append((method, url, headers, body, timeout))
            return 200, (b'{"job": null}' if url.endswith("/claim") else b'{"devices": []}')

        self.transport = transport

    def test_requires_https_and_rejects_embedded_credentials(self):
        for url in (
            "http://yuki.example", "https://user:pass@yuki.example",
            "https://yuki.example/path", "https://yuki.example/path?token=x", "https://yuki.example/#fragment",
        ):
            with self.subTest(url=url), self.assertRaises(ValueError):
                RemoteYukiOwnerClient(url, transport=self.transport)

    def test_remote_login_stores_only_session_token_in_client_and_logout_revokes(self):
        token = "s" * 43

        def transport(method, url, headers, body, timeout):
            self.calls.append((method, url, headers, body, timeout))
            if url.endswith("/v1/auth/login"):
                return 200, (
                    b'{"access_token":"' + token.encode() +
                    b'","token_type":"Bearer","expires_at":"2030-01-01T00:00:00+00:00",'
                    b'"user":{"user_id":"owner-1","username":"alice","role":"user"}}'
                )
            return 200, b'{"logged_out":true}'

        client = RemoteYukiOwnerClient("https://yuki.example", transport=transport)
        session = client.login("alice", "a-secure-password")
        self.assertEqual((session.owner_id, session.username, session.role), ("owner-1", "alice", "user"))
        self.assertNotIn(token, repr(session))
        self.assertEqual(client.owner_token, token)
        self.assertTrue(client.logout())
        self.assertIsNone(client.owner_token)
        self.assertEqual(self.calls[0][0:2], ("POST", "https://yuki.example/v1/auth/login"))
        self.assertEqual(self.calls[1][0:2], ("POST", "https://yuki.example/v1/auth/logout"))
        self.assertEqual(self.calls[1][2]["Authorization"], "Bearer " + token)

    def test_owner_token_is_used_for_owner_control_plane(self):
        client = RemoteYukiOwnerClient(
            "https://yuki.example", owner_token="o" * 32,
            transport=self.transport,
        )
        client.list_devices()
        self.assertEqual(self.calls[0][2]["Authorization"], "Bearer " + "o" * 32)

    def test_never_follows_or_retries_redirects(self):
        def redirect(*args):
            self.calls.append(args)
            return 302, b'{"error":"redirect"}'
        client = RemoteYukiOwnerClient(
            "https://yuki.example", owner_token="o" * 32, transport=redirect,
        )
        with self.assertRaises(RemoteYukiError):
            client.list_devices()
        self.assertEqual(len(self.calls), 1)

    def test_rejects_duplicate_and_non_finite_response_json(self):
        for payload in (b'{"devices":[],"devices":[]}', b'{"value":NaN}'):
            client = RemoteYukiOwnerClient(
                "https://yuki.example", owner_token="o" * 32,
                transport=lambda *args, payload=payload: (200, payload),
            )
            with self.assertRaises(RemoteYukiError):
                client.list_devices()

    def test_rejects_excessively_nested_response_json(self):
        payload = b'{"value":' + (b'[' * 3000) + b'0' + (b']' * 3000) + b'}'
        client = RemoteYukiOwnerClient(
            "https://yuki.example", owner_token="o" * 32,
            transport=lambda *args: (200, payload),
        )
        with self.assertRaisesRegex(RemoteYukiError, "invalid_server_response"):
            client.list_devices()

    def test_pairing_does_not_send_owner_token(self):
        client = RemoteYukiOwnerClient(
            "https://yuki.example", owner_token="o" * 32,
            transport=self.transport,
        )
        client.pair_device("p" * 32, "Windows workstation")
        self.assertNotIn("Authorization", self.calls[0][2])
        self.assertEqual(json.loads(self.calls[0][3]), {
            "code": "p" * 32, "name": "Windows workstation",
        })

    def test_owner_job_listing_and_cancellation_use_authenticated_routes(self):
        job_id = "a" * 32

        def transport(method, url, headers, body, timeout):
            self.calls.append((method, url, headers, body, timeout))
            if method == "GET":
                return 200, b'{"jobs":[{"job_id":"' + job_id.encode() + b'"}]}'
            return 200, b'{"cancelled":true}'

        client = RemoteYukiOwnerClient(
            "https://yuki.example", owner_token="o" * 32,
            transport=transport,
        )
        self.assertEqual(client.list_inference_jobs(), [{"job_id": job_id}])
        self.assertTrue(client.cancel_inference(job_id))
        self.assertEqual(self.calls[0][0:2], ("GET", "https://yuki.example/v1/inference/jobs"))
        self.assertEqual(self.calls[1][0:2], (
            "POST", "https://yuki.example/v1/inference/jobs/" + job_id + "/cancel",
        ))
        self.assertTrue(all(call[2]["Authorization"] == "Bearer " + "o" * 32 for call in self.calls))

    def test_cancellation_rejects_invalid_job_id_without_network(self):
        client = RemoteYukiOwnerClient(
            "https://yuki.example", owner_token="o" * 32,
            transport=self.transport,
        )
        with self.assertRaises(ValueError):
            client.cancel_inference("../not-a-job")
        self.assertEqual(self.calls, [])

    def test_requires_credentials_before_network_access(self):
        client = RemoteYukiOwnerClient("https://yuki.example", transport=self.transport)
        with self.assertRaises(PermissionError):
            client.list_devices()
        self.assertEqual(self.calls, [])

    def test_rejects_invalid_job_and_device_identifiers(self):
        client = RemoteYukiOwnerClient(
            "https://yuki.example", owner_token="o" * 32,
            transport=self.transport,
        )
        with self.assertRaises(ValueError):
            client.get_inference("../secret")
        with self.assertRaises(ValueError):
            client.revoke_device("device/other")
        self.assertEqual(self.calls, [])


class RemoteDeviceCredentialStoreTests(unittest.TestCase):
    class MemoryKeyring:
        def __init__(self):
            self.values = {}
        def set_password(self, service, account, value):
            self.values[(service, account)] = value
        def get_password(self, service, account):
            return self.values.get((service, account))
        def delete_password(self, service, account):
            del self.values[(service, account)]

    def test_round_trip_and_delete_device_token(self):
        vault = self.MemoryKeyring()
        store = RemoteDeviceCredentialStore("test-owner", vault)
        device_id = "dev_" + "a" * 32
        store.save(device_id, "d" * 43)
        self.assertEqual(store.get(device_id), "d" * 43)
        self.assertTrue(store.delete(device_id))
        self.assertIsNone(store.get(device_id))
        self.assertFalse(store.delete(device_id))

    def test_rejects_invalid_identifiers_and_tokens_before_vault_access(self):
        vault = self.MemoryKeyring()
        store = RemoteDeviceCredentialStore(vault)
        for device_id, token in (("../other", "d" * 43), ("dev_1", "short")):
            with self.subTest(device_id=device_id), self.assertRaises(ValueError):
                store.save(device_id, token)
        self.assertEqual(vault.values, {})

    def test_fails_closed_when_vault_write_cannot_be_verified(self):
        class BrokenVault(self.MemoryKeyring):
            def get_password(self, service, account):
                return None
        store = RemoteDeviceCredentialStore("test-owner", BrokenVault())
        with self.assertRaisesRegex(RuntimeError, "device_credential_store_failed"):
            store.save("dev_" + "b" * 32, "d" * 43)


if __name__ == "__main__":
    unittest.main()
