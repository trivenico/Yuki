"""Trusted host composition for encrypted inference-job storage."""
from __future__ import annotations

from core.device_pairing import DevicePairingService
from core.inference_jobs import InferenceJobService
from core.device_resource_reservations import DeviceResourceReservationService
from core.inference_payload_cipher import ChunkedInferencePayloadCipher
from core.oauth_aead import AESGCMCredentialCipher
from core.oauth_os_key_provider import OSKeyringOAuthKeyProvider


def build_inference_job_service(
    database_path: str,
    pairing: DevicePairingService,
    *,
    key_provider=None,
    lease_seconds: int = 120,
    max_jobs_per_owner: int = 1000,
    reservation_service: DeviceResourceReservationService | None = None,
) -> InferenceJobService:
    """Build inference storage with mandatory OS-keyring-backed encryption.

    Key creation is intentionally not performed here. Operators must run the
    explicit yuki security inference-keys initialize command first.
    Missing or unavailable historical keys fail startup and reads closed.
    """
    provider = key_provider or OSKeyringOAuthKeyProvider(service_name="yuki")
    provider.current_key()  # fail before opening inference storage if key custody is unavailable
    payload_cipher = ChunkedInferencePayloadCipher(AESGCMCredentialCipher(provider))
    return InferenceJobService(
        database_path,
        pairing,
        lease_seconds=lease_seconds,
        max_jobs_per_owner=max_jobs_per_owner,
        cipher=payload_cipher,
        reservation_service=reservation_service,
    )
