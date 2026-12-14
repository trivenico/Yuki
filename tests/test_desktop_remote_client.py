"""Security and contract tests for the HTTPS remote device client."""
import json
import unittest

from ui.desktop.remote import RemoteYukiClient, RemoteYukiError


class RemoteYukiClientTests(unittest.TestCase):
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
                RemoteYukiClient(url, transport=self.transport)

    def test_owner_and_device_credentials_are_separate(self):
        client = RemoteYukiClient(
            "https://yuki.example", owner_token="o" * 32,
            device_token="d" * 32, transport=self.transport,
        )
        client.list_devices()
        client.claim_inference()
        self.assertEqual(self.calls[0][2]["Authorization"], "Bearer " + "o" * 32)
        self.assertEqual(self.calls[1][2]["Authorization"], "Bearer " + "d" * 32)

    def test_never_follows_or_retries_redirects(self):
        def redirect(*args):
            self.calls.append(args)
            return 302, b'{"error":"redirect"}'
        client = RemoteYukiClient(
            "https://yuki.example", owner_token="o" * 32, transport=redirect,
        )
        with self.assertRaises(RemoteYukiError):
            client.list_devices()
        self.assertEqual(len(self.calls), 1)

    def test_rejects_duplicate_and_non_finite_response_json(self):
        for payload in (b'{"devices":[],"devices":[]}', b'{"value":NaN}'):
            client = RemoteYukiClient(
                "https://yuki.example", owner_token="o" * 32,
                transport=lambda *args, payload=payload: (200, payload),
            )
            with self.assertRaises(RemoteYukiError):
                client.list_devices()

    def test_pairing_does_not_send_owner_token(self):
        client = RemoteYukiClient(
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

        client = RemoteYukiClient(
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

    def test_inference_payloads_are_bounded_before_network_access(self):
        client = RemoteYukiClient(
            "https://yuki.example", owner_token="o" * 32,
            device_token="d" * 32, transport=self.transport,
        )
        with self.assertRaises(ValueError):
            client.submit_inference(model_id="bad model", device_id="dev_123", input_text="hello")
        with self.assertRaises(ValueError):
            client.submit_inference(model_id="model", device_id="dev_123", input_text="x" * 64_001)
        with self.assertRaises(ValueError):
            client.complete_inference("a" * 32, lease_token="bad", result_text="done")
        self.assertEqual(self.calls, [])

    def test_cancellation_rejects_invalid_job_id_without_network(self):
        client = RemoteYukiClient(
            "https://yuki.example", owner_token="o" * 32,
            transport=self.transport,
        )
        with self.assertRaises(ValueError):
            client.cancel_inference("../not-a-job")
        self.assertEqual(self.calls, [])

    def test_requires_credentials_before_network_access(self):
        client = RemoteYukiClient("https://yuki.example", transport=self.transport)
        with self.assertRaises(PermissionError):
            client.list_devices()
        self.assertEqual(self.calls, [])

    def test_rejects_invalid_job_and_device_identifiers(self):
        client = RemoteYukiClient(
            "https://yuki.example", owner_token="o" * 32,
            transport=self.transport,
        )
        with self.assertRaises(ValueError):
            client.get_inference("../secret")
        with self.assertRaises(ValueError):
            client.revoke_device("device/other")
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
