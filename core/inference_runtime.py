"""Trusted host factory for encrypted inference job payload storage."""
from __future__ import annotations

from core.device_pairing import DevicePairingService
from core.inference_jobs import InferenceJobService
from core.device_resource_reservations import DeviceResourceReservationService
from core.oauth_aead import AESGCMCredentialCipher
from core.oauth_os_key_provider import OSKeyringOAuthKeyProvider


def build_inference_job_service(
    database_path: str,
    pairing: DevicePairingService,
    *,
    key_provider: OSKeyringOAuthKeyProvider | None = None,
    lease_seconds: int = 120,
    max_jobs_per_owner: int = 1000,
    reservation_service: DeviceResourceReservationService | None = None,
) -> InferenceJobService:
    """Build encrypted inference storage using an already initialized OS keyring.

    Key bootstrap is deliberately an explicit operator action. This factory
    never creates replacement key material when credentials are missing.
    """
    provider = key_provider or OSKeyringOAuthKeyProvider(service_name="yuki")
    provider.current_key()  # fail during startup if key custody is unavailable
    cipher = AESGCMCredentialCipher(provider, max_plaintext_bytes=300_000)
    return InferenceJobService(
        database_path,
        pairing,
        lease_seconds=lease_seconds,
        max_jobs_per_owner=max_jobs_per_owner,
        cipher=cipher,
        reservation_service=reservation_service,
    )
