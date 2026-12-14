import unittest
from types import SimpleNamespace

from core.oauth_disconnect_service import OAuthDisconnectError, OAuthDisconnectService


class Vault:
    def __init__(self, credential=None, disconnect_result=True, disconnect_error=None):
        self.credential = credential
        self.disconnect_result = disconnect_result
        self.disconnect_error = disconnect_error
        self.deleted = False
        self.operation = None

    def get(self, **kwargs):
        if self.operation and (
            self.operation["state"] != "local_deleted"
            or self.operation["remote_outcome"] == "unknown"
        ):
            return None
        return self.credential

    def get_disconnect_operation(self, **kwargs):
        if self.operation and (
            self.operation["state"] != "local_deleted"
            or self.operation["remote_outcome"] == "unknown"
        ):
            return dict(self.operation)
        return None

    def get_for_disconnect(self, *, expected_version, credential_generation, **kwargs):
        if (
            self.operation
            and self.operation["state"] in ("pending", "outcome_unknown", "remote_result_recorded")
            and self.operation["credential_version"] == expected_version
            and self.operation["credential_generation"] == credential_generation
        ):
            return self.credential
        return None

    def begin_disconnect(self, **kwargs):
        self.begin_disconnect_kwargs = kwargs
        if getattr(self.credential, "refresh_state", "ready") == "in_progress" or self.operation:
            return False
        self.credential.refresh_state = "uncertain"
        self.operation = {
            "credential_generation": kwargs["credential_generation"],
            "credential_version": kwargs["expected_version"],
            "state": "pending",
            "remote_outcome": "not_attempted",
        }
        return True

    def mark_disconnect_outcome_unknown(self, **kwargs):
        if not self.operation or self.operation["state"] != "pending":
            return False
        self.operation["state"] = "outcome_unknown"
        self.operation["remote_outcome"] = "unknown"
        return True

    def record_disconnect_outcome(self, *, remote_outcome, **kwargs):
        if not self.operation or self.operation["state"] not in ("pending", "outcome_unknown"):
            return False
        self.operation["remote_outcome"] = remote_outcome
        self.operation["state"] = (
            "outcome_unknown" if remote_outcome == "unknown" else "remote_result_recorded"
        )
        return True

    def finish_disconnect(self, **kwargs):
        self.disconnect_kwargs = kwargs
        if self.disconnect_error:
            raise self.disconnect_error
        if not self.operation or self.operation["state"] != "remote_result_recorded":
            return False
        self.deleted = True
        self.credential = None
        self.operation["state"] = "local_deleted"
        return self.disconnect_result


class Transport:
    def __init__(self, error=None, status=200):
        self.error = error
        self.status = status
        self.calls = []

    def request_form_status(self, endpoint, *, fields):
        self.calls.append((endpoint, fields))
        if self.error:
            raise self.error
        return self.status


class OAuthDisconnectServiceTests(unittest.TestCase):
    def credential(self):
        return SimpleNamespace(
            access_token="secret-access-token",
            refresh_token="secret-refresh-token",
            version=7,
            credential_generation="a" * 64,
            refresh_state="ready",
        )

    def service(self, vault, transport, *, endpoint="https://auth.example.com/revoke"):
        return OAuthDisconnectService(
            credential_vault=vault, transport=transport,
            provider_id="provider", client_id="client",
            revocation_endpoint=endpoint,
        )

    def disconnect(self, service, generation="a" * 64):
        return service.disconnect(
            owner_id="owner", account_id="account",
            expected_credential_generation=generation,
        )

    def test_refresh_in_progress_prevents_disconnect_revocation(self):
        credential = self.credential()
        credential.refresh_state = "in_progress"
        vault, transport = Vault(credential), Transport()
        result = self.disconnect(self.service(vault, transport))
        self.assertFalse(result["disconnected"])
        self.assertFalse(result["revocation_attempted"])
        self.assertEqual(transport.calls, [])
        self.assertFalse(vault.deleted)

    def test_disconnect_fences_refresh_before_remote_revocation(self):
        credential = self.credential()
        vault, transport = Vault(credential), Transport()
        original_request = transport.request_form_status

        def request(endpoint, *, fields):
            self.assertEqual(credential.refresh_state, "uncertain")
            self.assertEqual(vault.operation["state"], "outcome_unknown")
            return original_request(endpoint, fields=fields)

        transport.request_form_status = request
        result = self.disconnect(self.service(vault, transport))
        self.assertTrue(result["disconnected"])
        self.assertEqual(credential.refresh_state, "uncertain")
        self.assertTrue(vault.deleted)

    def test_revokes_refresh_token_then_deletes_local_credentials(self):
        vault, transport = Vault(self.credential()), Transport()
        result = self.disconnect(self.service(vault, transport))
        self.assertEqual(transport.calls[0][1]["token"], "secret-refresh-token")
        self.assertTrue(vault.deleted)
        self.assertTrue(result["remote_revoked"])
        self.assertTrue(result["disconnected"])
        self.assertEqual(vault.disconnect_kwargs["expected_version"], 7)
        self.assertEqual(vault.disconnect_kwargs["credential_generation"], "a" * 64)
        self.assertNotIn("secret-refresh-token", repr(result))
        self.assertEqual(vault.operation["state"], "local_deleted")

    def test_non_2xx_and_malformed_statuses_remain_unknown(self):
        for status in (302, 400, 401, 429, 500, None, True, "200"):
            with self.subTest(status=status):
                vault = Vault(self.credential())
                transport = Transport(status=status)
                result = self.disconnect(self.service(vault, transport))
                self.assertEqual(len(transport.calls), 1)
                self.assertFalse(vault.deleted)
                self.assertFalse(result["remote_revoked"])
                self.assertFalse(result["local_credential_deleted"])
                self.assertEqual(vault.operation["remote_outcome"], "unknown")
                self.assertEqual(vault.operation["state"], "outcome_unknown")

    def test_valid_204_response_confirms_revocation(self):
        vault = Vault(self.credential())
        transport = Transport(status=204)
        result = self.disconnect(self.service(vault, transport))
        self.assertTrue(result["remote_revoked"])
        self.assertTrue(result["local_credential_deleted"])
        self.assertEqual(vault.operation["remote_outcome"], "succeeded")

    def test_remote_failure_keeps_grant_blocked_until_operator_resolution(self):
        vault, transport = Vault(self.credential()), Transport(RuntimeError("secret failure"))
        result = self.disconnect(self.service(vault, transport))
        self.assertEqual(len(transport.calls), 1)
        self.assertFalse(vault.deleted)
        self.assertFalse(result["remote_revoked"])
        self.assertTrue(result["disconnected"])
        self.assertFalse(result["local_credential_deleted"])
        self.assertEqual(vault.operation["remote_outcome"], "unknown")
        self.assertEqual(vault.operation["state"], "outcome_unknown")
        self.assertIsNone(vault.get(owner_id="owner", provider_id="provider", account_id="account"))

    def test_unknown_outcome_after_restart_is_never_replayed(self):
        vault, transport = Vault(self.credential()), Transport()
        vault.operation = {
            "credential_generation": "a" * 64,
            "credential_version": 7,
            "state": "outcome_unknown",
            "remote_outcome": "unknown",
        }
        result = self.disconnect(self.service(vault, transport))
        self.assertEqual(transport.calls, [])
        self.assertTrue(result["disconnected"])
        self.assertFalse(result["local_credential_deleted"])
        self.assertFalse(result["remote_revoked"])
        self.assertFalse(vault.deleted)
        self.assertEqual(vault.operation["state"], "outcome_unknown")
        self.assertIsNone(vault.get(owner_id="owner", provider_id="provider", account_id="account"))

    def test_pending_operation_can_resume_once_after_restart(self):
        vault, transport = Vault(self.credential()), Transport()
        vault.operation = {
            "credential_generation": "a" * 64,
            "credential_version": 7,
            "state": "pending",
            "remote_outcome": "not_attempted",
        }
        result = self.disconnect(self.service(vault, transport))
        self.assertEqual(len(transport.calls), 1)
        self.assertTrue(result["remote_revoked"])
        self.assertTrue(result["disconnected"])

    def test_newer_credential_is_never_revoked_by_stale_registry_version(self):
        vault, transport = Vault(self.credential()), Transport()
        result = self.disconnect(self.service(vault, transport), "b" * 64)
        self.assertFalse(result["disconnected"])
        self.assertFalse(result["revocation_attempted"])
        self.assertEqual(transport.calls, [])
        self.assertFalse(vault.deleted)

    def test_without_revocation_endpoint_still_disconnects_locally(self):
        vault = Vault(self.credential())
        service = OAuthDisconnectService(
            credential_vault=vault, transport=object(),
            provider_id="provider", client_id="client",
        )
        result = self.disconnect(service)
        self.assertTrue(result["disconnected"])
        self.assertFalse(result["revocation_attempted"])
        self.assertFalse(result["remote_revoked"])
        self.assertEqual(vault.operation["remote_outcome"], "not_attempted")

    def test_missing_credential_still_clears_local_record(self):
        vault = Vault(None, disconnect_result=False)
        result = self.disconnect(self.service(vault, Transport()))
        self.assertTrue(result["disconnected"])

    def test_local_delete_failure_is_sanitized(self):
        vault = Vault(self.credential(), disconnect_error=RuntimeError("secret"))
        with self.assertRaises(OAuthDisconnectError) as caught:
            self.disconnect(self.service(vault, Transport(), endpoint=None))
        self.assertNotIn("secret", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
