"""Secure host-side loading of provider receipt verification public keys."""
from __future__ import annotations

import base64
import binascii
import os
import re
from collections.abc import Callable, Mapping

from core.mcp_provider_receipts import Ed25519MCPProviderReceiptVerifier

_ENV_NAME = re.compile(r"^[A-Z][A-Z0-9_]{0,127}$")


def build_provider_receipt_verifier(
    key_references: Mapping[tuple[str, str], str],
    *,
    replay_guard: Callable,
    secret_resolver: Callable[[str], str] | None = None,
) -> Ed25519MCPProviderReceiptVerifier:
    """Resolve raw Ed25519 public keys from host secret references.

    ``key_references`` contains only (provider_id, account_id) -> environment
    variable/secret reference names. It must never contain key material. The
    resolver returns canonical standard-base64 encoding of exactly 32 bytes.
    """
    if not isinstance(key_references, Mapping) or not key_references:
        raise ValueError("provider_receipt_key_references_required")
    if not callable(replay_guard):
        raise ValueError("durable_provider_receipt_replay_guard_required")
    if secret_resolver is None:
        secret_resolver = os.environ.get
    if not callable(secret_resolver):
        raise TypeError("provider_receipt_secret_resolver_must_be_callable")
    keys = {}
    used_references = set()
    for identity, reference in key_references.items():
        if (not isinstance(identity, tuple) or len(identity) != 2
                or any(not isinstance(part, str) or not part.strip() or len(part) > 256 for part in identity)):
            raise ValueError("provider_receipt_key_identity_invalid")
        if not isinstance(reference, str) or not _ENV_NAME.fullmatch(reference):
            raise ValueError("provider_receipt_key_reference_invalid")
        if reference in used_references:
            raise ValueError("provider_receipt_key_reference_reused")
        used_references.add(reference)
        encoded = secret_resolver(reference)
        if not isinstance(encoded, str) or not encoded or len(encoded) > 128:
            raise ValueError("provider_receipt_public_key_secret_missing")
        try:
            raw = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValueError("provider_receipt_public_key_encoding_invalid") from exc
        if len(raw) != 32:
            raise ValueError("provider_receipt_public_key_length_invalid")
        keys[identity] = raw
    return Ed25519MCPProviderReceiptVerifier(keys, replay_guard=replay_guard)