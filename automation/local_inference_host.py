"""Authenticated composition boundary for a local inference worker.

The caller supplies an authenticated Yuki session, never an owner ID or raw
device token. This module resolves the owner, checks active pairing, retrieves
the device secret from the native credential store, and revalidates the token
before constructing the worker. It starts no threads or background services.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping

from automation.local_inference_worker import LocalInferenceWorker
from core.device_credential_store import DeviceCredentialStore


def build_local_inference_worker(
    *,
    auth_service,
    pairing_service,
    jobs,
    owner_session_token: str,
    device_id: str,
    providers: Mapping,
    credential_store_factory: Callable | None = None,
    worker_factory: Callable | None = None,
):
    """Build a worker only for the active device owned by the session principal.

    The factory seams support tests and trusted host composition. The credential
    factory is called only after resolving the live session; the worker factory
    is called only after the device token has been checked against pairing data.
    """
    if not isinstance(owner_session_token, str) or not 20 <= len(owner_session_token) <= 256:
        raise PermissionError("authenticated_owner_session_required")
    if not isinstance(device_id, str) or not 1 <= len(device_id) <= 128:
        raise ValueError("invalid_device_id")
    if not callable(getattr(auth_service, "resolve_session", None)):
        raise TypeError("auth_service_must_resolve_sessions")
    if not callable(getattr(pairing_service, "owns_active_device", None)) or not callable(
        getattr(pairing_service, "authenticate_device", None)
    ):
        raise TypeError("pairing_service_must_authenticate_and_check_ownership")
    if getattr(jobs, "pairing", None) is not pairing_service:
        raise ValueError("jobs_and_worker_host_must_share_pairing_service")

    principal = auth_service.resolve_session(owner_session_token)
    owner_id = getattr(principal, "user_id", None)
    if not isinstance(owner_id, str) or not owner_id.strip():
        raise PermissionError("authenticated_owner_session_required")
    if not pairing_service.owns_active_device(owner_id, device_id):
        raise PermissionError("active_owner_device_required")

    factory = credential_store_factory or DeviceCredentialStore
    if not callable(factory):
        raise TypeError("credential_store_factory_must_be_callable")
    credential_store = factory(owner_id)
    if not callable(getattr(credential_store, "get_token", None)):
        raise TypeError("credential_store_must_provide_get_token")
    token = credential_store.get_token(device_id)

    # Revalidate the vault secret against the authoritative pairing database.
    # This rejects revoked devices and credentials belonging to another
    # owner/device before any worker object can be constructed.
    device = pairing_service.authenticate_device(token)
    if (
        device is None
        or getattr(device, "owner_id", None) != owner_id
        or getattr(device, "device_id", None) != device_id
    ):
        raise PermissionError("device_credential_owner_or_pairing_mismatch")

    constructor = worker_factory or LocalInferenceWorker
    if not callable(constructor):
        raise TypeError("worker_factory_must_be_callable")
    return constructor(jobs, token, providers)
