import unittest
from types import SimpleNamespace

from core.oauth_disconnect_service import OAuthDisconnectError, OAuthDisconnectService


class Vault:
    def __init__(self, credential=None, disconnect_result=True, disconnect_error=None):
        self.credential = credential
        self.disconnect_result = disconnect_result
        self.disconnect_error = disconnect_error
        self.deleted = False
        self.disconnect_kwargs = []
    def get(self, **kwargs):
        return self.credential
    def disconnect(self, **kwargs):
        self.disconnect_kwargs.append(kwargs)
        if self.disconnect_error:
            raise self.disconnect_error
        self.deleted = True
        return self.disconnect_result


class Transport:
    def __init__(self, error=None):
        self.error = error
        self.calls = []
    def request_form_status(self, endpoint, *, fields):
        self.calls.append((endpoint, fields))
        if self.error:
            raise self.error
        return 200


class OAuthDisconnectServiceTests(unittest.TestCase):
    def credential(self):
        return SimpleNamespace(
            access_token="secret-access-token",
            refresh_token="secret-refresh-token",
            version=7,
        )

    def test_revokes_refresh_token_then_deletes_local_credentials(self):
        vault, transport = Vault(self.credential()), Transport()
        service = OAuthDisconnectService(
            credential_vault=vault, transport=transport,
            provider_id="provider", client_id="client",
            revocation_endpoint="https://auth.example.com/revoke",
        )
        result = service.disconnect(owner_id="owner", account_id="account")
        self.assertEqual(transport.calls[0][1]["token"], "secret-refresh-token")
        self.assertTrue(vault.deleted)
        self.assertEqual(vault.disconnect_kwargs[0]["expected_version"], 7)
        self.assertTrue(result["remote_revoked"])
        self.assertTrue(result["disconnected"])
        self.assertNotIn("secret-refresh-token", repr(result))

    def test_remote_failure_still_deletes_local_credentials_without_retry(self):
        vault, transport = Vault(self.credential()), Transport(RuntimeError("secret failure"))
        service = OAuthDisconnectService(
            credential_vault=vault, transport=transport,
            provider_id="provider", client_id="client",
            revocation_endpoint="https://auth.example.com/revoke",
        )
        result = service.disconnect(owner_id="owner", account_id="account")
        self.assertEqual(len(transport.calls), 1)
        self.assertTrue(vault.deleted)
        self.assertFalse(result["remote_revoked"])
        self.assertEqual(vault.disconnect_kwargs[0]["expected_version"], 7)
        self.assertTrue(result["disconnected"])

    def test_only_exact_integer_2xx_status_confirms_remote_revocation(self):
        class StatusTransport:
            def __init__(self, status):
                self.status = status
                self.calls = 0
            def request_form_status(self, endpoint, *, fields):
                self.calls += 1
                return self.status

        for status in (199, 300, 302, True, "200", None):
            with self.subTest(status=status):
                vault = Vault(self.credential())
                transport = StatusTransport(status)
                service = OAuthDisconnectService(
                    credential_vault=vault, transport=transport,
                    provider_id="provider", client_id="client",
                    revocation_endpoint="https://auth.example.com/revoke",
                )
                result = service.disconnect(owner_id="owner", account_id="account")
                self.assertEqual(transport.calls, 1)
                self.assertTrue(result["disconnected"])
                self.assertFalse(result["remote_revoked"])

    def test_without_revocation_endpoint_still_disconnects_locally(self):
        vault = Vault(self.credential())
        service = OAuthDisconnectService(
            credential_vault=vault, transport=object(),
            provider_id="provider", client_id="client",
        )
        result = service.disconnect(owner_id="owner", account_id="account")
        self.assertTrue(result["disconnected"])
        self.assertFalse(result["revocation_attempted"])
        self.assertFalse(result["remote_revoked"])

    def test_missing_credential_still_clears_local_record(self):
        vault = Vault(None, disconnect_result=False)
        service = OAuthDisconnectService(
            credential_vault=vault, transport=object(),
            provider_id="provider", client_id="client",
        )
        result = service.disconnect(owner_id="owner", account_id="account")
        self.assertFalse(result["disconnected"])
        self.assertEqual(vault.disconnect_kwargs, [])


    def test_stale_version_delete_fails_with_generation_conflict(self):
        credential = self.credential()
        vault = Vault(credential, disconnect_result=False)
        service = OAuthDisconnectService(
            credential_vault=vault, transport=object(),
            provider_id="provider", client_id="client",
        )
        with self.assertRaisesRegex(
            OAuthDisconnectError, "credential_changed_during_disconnect",
        ) as caught:
            service.disconnect(owner_id="owner", account_id="account")
        self.assertEqual(caught.exception.code, "credential_changed_during_disconnect")
        self.assertEqual(vault.disconnect_kwargs[0]["expected_version"], 7)

    def test_missing_credential_does_not_issue_unfenced_delete(self):
        vault = Vault(None)
        service = OAuthDisconnectService(
            credential_vault=vault, transport=object(),
            provider_id="provider", client_id="client",
        )
        result = service.disconnect(owner_id="owner", account_id="account")
        self.assertFalse(result["disconnected"])
        self.assertEqual(vault.disconnect_kwargs, [])

    def test_credential_without_valid_version_fails_closed(self):
        vault = Vault(SimpleNamespace(access_token="access", refresh_token=None, version=True))
        service = OAuthDisconnectService(
            credential_vault=vault, transport=object(),
            provider_id="provider", client_id="client",
        )
        with self.assertRaisesRegex(OAuthDisconnectError, "credential_version_unavailable"):
            service.disconnect(owner_id="owner", account_id="account")
        self.assertEqual(vault.disconnect_kwargs, [])

    def test_local_delete_failure_is_sanitized(self):
        vault = Vault(self.credential(), disconnect_error=RuntimeError("secret"))
        service = OAuthDisconnectService(
            credential_vault=vault, transport=object(),
            provider_id="provider", client_id="client",
        )
        with self.assertRaises(OAuthDisconnectError) as caught:
            service.disconnect(owner_id="owner", account_id="account")
        self.assertNotIn("secret", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
