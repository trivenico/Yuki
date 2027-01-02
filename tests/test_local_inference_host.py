"""Tests for authenticated local inference worker composition."""
from __future__ import annotations

import tempfile
import unittest
from types import SimpleNamespace

from automation.local_inference_host import build_local_inference_worker
from core.auth import BuiltInAuthService
from core.device_pairing import DevicePairingService
from core.inference_jobs import InferenceJobService
from providers.ollama import OllamaProvider
from automation.local_inference_worker import LocalInferenceWorker


class FakeAuth:
    def __init__(self, principal):
        self.principal = principal

    def resolve_session(self, token):
        return self.principal if token == "s" * 32 else None


class FakePairing:
    def __init__(self, device):
        self.device = device
        self.active = True

    def owns_active_device(self, owner_id, device_id):
        return bool(
            self.active
            and self.device is not None
            and self.device.owner_id == owner_id
            and self.device.device_id == device_id
        )

    def authenticate_device(self, token):
        if not self.active or token != "d" * 32:
            return None
        return self.device


class FakeCredentialStore:
    def __init__(self, token):
        self.token = token
        self.requested_device = None

    def get_token(self, device_id):
        self.requested_device = device_id
        return self.token


class FakeWorker:
    def __init__(self, *args):
        self.args = args


class LocalInferenceHostTests(unittest.TestCase):
    def setUp(self):
        self.device = SimpleNamespace(owner_id="owner-1", device_id="device-1")
        self.auth = FakeAuth(SimpleNamespace(user_id="owner-1"))
        self.pairing = FakePairing(self.device)
        self.jobs = SimpleNamespace(pairing=self.pairing)
        self.store = FakeCredentialStore("d" * 32)
        self.factory_calls = []

    def build(self, **overrides):
        values = {
            "auth_service": self.auth,
            "pairing_service": self.pairing,
            "jobs": self.jobs,
            "owner_session_token": "s" * 32,
            "device_id": "device-1",
            "providers": {"local-model": object()},
            "credential_store_factory": lambda owner: (
                self.factory_calls.append(owner) or self.store
            ),
            "worker_factory": FakeWorker,
        }
        values.update(overrides)
        return build_local_inference_worker(**values)

    def test_builds_worker_only_after_session_owner_and_pairing_checks(self):
        providers = {"local-model": object()}
        worker = self.build(providers=providers)
        self.assertEqual(self.factory_calls, ["owner-1"])
        self.assertIs(worker.args[0], self.jobs)
        self.assertEqual(worker.args[1], "d" * 32)
        self.assertIs(worker.args[2], providers)
        self.assertEqual(self.store.requested_device, "device-1")

    def test_rejects_missing_or_expired_owner_session_before_vault_access(self):
        self.auth.principal = None
        with self.assertRaisesRegex(PermissionError, "authenticated_owner_session_required"):
            self.build()
        self.assertEqual(self.factory_calls, [])

    def test_rejects_device_owned_by_another_account_before_vault_access(self):
        self.device.owner_id = "other-owner"
        with self.assertRaisesRegex(PermissionError, "active_owner_device_required"):
            self.build()
        self.assertEqual(self.factory_calls, [])

    def test_rejects_revoked_device_before_vault_access(self):
        self.pairing.active = False
        with self.assertRaisesRegex(PermissionError, "active_owner_device_required"):
            self.build()
        self.assertEqual(self.factory_calls, [])

    def test_rejects_vault_token_for_another_device_or_owner(self):
        self.pairing.device = SimpleNamespace(owner_id="other-owner", device_id="device-1")
        with self.assertRaisesRegex(PermissionError, "device_credential_owner_or_pairing_mismatch"):
            self.build()
        self.assertEqual(self.factory_calls, ["owner-1"])

    def test_rejects_revocation_between_initial_check_and_token_validation(self):
        def revoke_during_vault_lookup(owner):
            self.pairing.active = False
            return self.store

        with self.assertRaisesRegex(PermissionError, "device_credential_owner_or_pairing_mismatch"):
            self.build(credential_store_factory=revoke_during_vault_lookup)

    def test_rejects_jobs_bound_to_a_different_pairing_service(self):
        self.jobs.pairing = object()
        with self.assertRaisesRegex(ValueError, "jobs_and_worker_host_must_share_pairing_service"):
            self.build()
        self.assertEqual(self.factory_calls, [])

    def test_composes_against_real_auth_and_pairing_services(self):
        with tempfile.TemporaryDirectory() as root:
            database = f"{root}/identity.sqlite3"
            auth = BuiltInAuthService(database, password_iterations=100_000)
            user = auth.create_account("worker-owner", "a sufficiently long password")
            session = auth.authenticate("worker-owner", "a sufficiently long password")
            pairing = DevicePairingService(database)
            challenge = pairing.create_pairing_challenge(user.user_id)
            credential = pairing.pair_device(challenge.code, "local worker")
            jobs = InferenceJobService(database, pairing)
            provider = OllamaProvider(model="test-model", timeout=45)
            providers = {"local-model": provider}

            worker = build_local_inference_worker(
                auth_service=auth,
                pairing_service=pairing,
                jobs=jobs,
                owner_session_token=session.token,
                device_id=credential.device.device_id,
                providers=providers,
                credential_store_factory=lambda owner: (
                    self.assertEqual(owner, user.user_id)
                    or FakeCredentialStore(credential.token)
                ),
            )

            self.assertIsInstance(worker, LocalInferenceWorker)
            self.assertIs(worker.jobs, jobs)
            self.assertEqual(worker.device_token, credential.token)
            self.assertIs(worker.providers["local-model"], provider)
            worker.close()
            auth.revoke_session(session.token)
            with self.assertRaisesRegex(PermissionError, "authenticated_owner_session_required"):
                build_local_inference_worker(
                    auth_service=auth,
                    pairing_service=pairing,
                    jobs=jobs,
                    owner_session_token=session.token,
                    device_id=credential.device.device_id,
                    providers=providers,
                    credential_store_factory=lambda owner: FakeCredentialStore(credential.token),
                    worker_factory=FakeWorker,
                )

    def test_rejects_invalid_session_token_without_resolving_owner(self):
        with self.assertRaisesRegex(PermissionError, "authenticated_owner_session_required"):
            self.build(owner_session_token="short")
        self.assertEqual(self.factory_calls, [])


if __name__ == "__main__":
    unittest.main()
