"""Trusted host factory for encrypted inference job payload storage."""
from __future__ import annotations

from core.device_pairing import DevicePairingService
from core.inference_jobs import InferenceJobService
from core.oauth_aead import AESGCMCredentialCipher
from core.oauth_os_key_provider import OSKeyringOAuthKeyProvider


def build_inference_job_service(database_path: str, pairing: DevicePairingService, *,
                                key_provider: OSKeyringOAuthKeyProvider | None = None,
                                lease_seconds: int = 120,
                                max_jobs_per_owner: int = 1000) -> InferenceJobService:
    """Construct an encrypted job store using the explicitly bootstrapped OS keyring.

    The provider must already be initialized by the host. This factory never
    creates or repairs key material implicitly.
    """
    provider = key_provider or OSKeyringOAuthKeyProvider()
    # Fail during application startup, not on the first inference request, if
    # the OS credential store is locked, missing, or only partially initialized.
    provider.current_key()
    cipher = AESGCMCredentialCipher(provider, max_plaintext_bytes=300_000)
    return InferenceJobService(
        database_path, pairing, lease_seconds=lease_seconds,
        max_jobs_per_owner=max_jobs_per_owner, cipher=cipher,
    )
