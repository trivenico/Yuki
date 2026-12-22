"""Chunked authenticated encryption for bounded inference payloads.

The underlying credential cipher deliberately has a small per-message bound.
This adapter keeps that primitive unchanged and composes independently
authenticated chunks for larger inference prompts/results. The outer key ID is
a format identifier; each chunk carries its own historical key ID so key
rotation during an encryption operation remains decryptable.
"""
from __future__ import annotations

import json
import re
import struct
from typing import Protocol


class PayloadCipherError(ValueError):
    """Malformed, oversized, or unauthenticated inference payload."""


class ChunkCipher(Protocol):
    def encrypt(self, plaintext: bytes, *, associated_data: bytes) -> tuple[str, bytes]: ...
    def decrypt(self, key_id: str, ciphertext: bytes, *, associated_data: bytes) -> bytes: ...


class ChunkedInferencePayloadCipher:
    """Authenticated envelope supporting payloads up to 256,000 bytes."""

    FORMAT_KEY_ID = "yuki-inference-chunks-v1"
    _MAGIC = b"YIP1"
    _HEADER = struct.Struct(">4sII")  # magic, plaintext byte length, chunk count
    _RECORD = struct.Struct(">BI")    # key-id byte length, ciphertext byte length
    _AAD_PREFIX = b"yuki-inference-payload-v1\x00"
    CHUNK_BYTES = 16_000
    MAX_PLAINTEXT_BYTES = 256_000
    MAX_CHUNKS = (MAX_PLAINTEXT_BYTES + CHUNK_BYTES - 1) // CHUNK_BYTES
    MAX_KEY_ID_BYTES = 128

    def __init__(self, cipher: ChunkCipher):
        if not callable(getattr(cipher, "encrypt", None)) or not callable(
            getattr(cipher, "decrypt", None)
        ):
            raise TypeError("cipher_must_implement_authenticated_encrypt_decrypt")
        self._cipher = cipher

    @classmethod
    def _chunk_aad(cls, associated_data: bytes, total: int, count: int, index: int) -> bytes:
        if not isinstance(associated_data, bytes) or not 1 <= len(associated_data) <= 4000:
            raise ValueError("invalid_associated_data")
        return (
            cls._AAD_PREFIX
            + struct.pack(">III", total, count, index)
            + struct.pack(">I", len(associated_data))
            + associated_data
        )

    def encrypt(self, plaintext: bytes, *, associated_data: bytes) -> tuple[str, bytes]:
        if not isinstance(plaintext, bytes) or len(plaintext) > self.MAX_PLAINTEXT_BYTES:
            raise ValueError("invalid_inference_payload_length")
        total = len(plaintext)
        count = max(1, (total + self.CHUNK_BYTES - 1) // self.CHUNK_BYTES)
        if count > self.MAX_CHUNKS:
            raise ValueError("invalid_inference_payload_length")
        envelope = bytearray(self._HEADER.pack(self._MAGIC, total, count))
        for index in range(count):
            start = index * self.CHUNK_BYTES
            chunk = plaintext[start : start + self.CHUNK_BYTES]
            # The base AEAD rejects empty messages; use an authenticated sentinel
            # for the valid empty-string inference result.
            encoded_chunk = chunk if total else b"\x00"
            key_id, encrypted = self._cipher.encrypt(
                encoded_chunk,
                associated_data=self._chunk_aad(associated_data, total, count, index),
            )
            if not isinstance(key_id, str):
                raise PayloadCipherError("invalid_chunk_key_id")
            try:
                key_bytes = key_id.encode("ascii")
            except UnicodeEncodeError:
                raise PayloadCipherError("invalid_chunk_key_id") from None
            if not 1 <= len(key_bytes) <= self.MAX_KEY_ID_BYTES:
                raise PayloadCipherError("invalid_chunk_key_id")
            if not isinstance(encrypted, bytes) or len(encrypted) > self.CHUNK_BYTES + 64:
                raise PayloadCipherError("invalid_chunk_ciphertext")
            envelope.extend(self._RECORD.pack(len(key_bytes), len(encrypted)))
            envelope.extend(key_bytes)
            envelope.extend(encrypted)
        return self.FORMAT_KEY_ID, bytes(envelope)

    def decrypt(self, key_id: str, ciphertext: bytes, *, associated_data: bytes) -> bytes:
        if key_id != self.FORMAT_KEY_ID:
            raise PayloadCipherError("unsupported_inference_payload_format")
        if not isinstance(ciphertext, bytes) or len(ciphertext) < self._HEADER.size:
            raise PayloadCipherError("invalid_inference_payload_envelope")
        if len(ciphertext) > self.MAX_PLAINTEXT_BYTES + self.MAX_CHUNKS * 256:
            raise PayloadCipherError("inference_payload_envelope_too_large")
        view = memoryview(ciphertext)
        magic, total, count = self._HEADER.unpack(view[: self._HEADER.size])
        if (
            magic != self._MAGIC
            or total > self.MAX_PLAINTEXT_BYTES
            or count != max(1, (total + self.CHUNK_BYTES - 1) // self.CHUNK_BYTES)
            or count > self.MAX_CHUNKS
        ):
            raise PayloadCipherError("invalid_inference_payload_header")
        offset = self._HEADER.size
        plaintext = bytearray()
        for index in range(count):
            if offset + self._RECORD.size > len(view):
                raise PayloadCipherError("truncated_inference_payload_record")
            key_len, encrypted_len = self._RECORD.unpack(
                view[offset : offset + self._RECORD.size]
            )
            offset += self._RECORD.size
            expected_plain = 1 if total == 0 else min(
                self.CHUNK_BYTES, total - index * self.CHUNK_BYTES
            )
            if (
                not 1 <= key_len <= self.MAX_KEY_ID_BYTES
                or not 16 + 12 + expected_plain <= encrypted_len <= expected_plain + 64
                or offset + key_len + encrypted_len > len(view)
            ):
                raise PayloadCipherError("invalid_inference_payload_record")
            try:
                chunk_key_id = bytes(view[offset : offset + key_len]).decode("ascii")
            except UnicodeDecodeError:
                raise PayloadCipherError("invalid_chunk_key_id") from None
            offset += key_len
            encrypted = bytes(view[offset : offset + encrypted_len])
            offset += encrypted_len
            chunk = self._cipher.decrypt(
                chunk_key_id,
                encrypted,
                associated_data=self._chunk_aad(associated_data, total, count, index),
            )
            if not isinstance(chunk, bytes) or len(chunk) != expected_plain:
                raise PayloadCipherError("invalid_decrypted_chunk_length")
            plaintext.extend(chunk)
        if offset != len(view):
            raise PayloadCipherError("trailing_inference_payload_data")
        if total == 0:
            if plaintext != b"\x00":
                raise PayloadCipherError("invalid_empty_inference_payload")
            return b""
        if len(plaintext) != total:
            raise PayloadCipherError("invalid_inference_payload_length")
        return bytes(plaintext)


_OPERATION_ID = __import__("re").compile(r"^[0-9a-f]{32}$")
_JOB_ID = __import__("re").compile(r"^[0-9a-f]{32}$")
_RESERVATION_OPERATION_KINDS = frozenset({
    "reserve", "bind", "renew", "complete", "cancel", "release", "reconcile",
})
_RESERVATION_OPERATION_FIELDS = frozenset({
    "reservation_secret", "completion_result",
})


def inference_reservation_operation_aad(
    operation_id: str,
    owner_id: str,
    job_id: str,
    operation_kind: str,
    field_name: str,
) -> bytes:
    """Build domain-separated AAD for sensitive reservation-journal payloads.

    This binds ciphertext to one immutable operation, owner, job, operation
    type, and field. It is deliberately distinct from inference-job payload
    AAD so a ciphertext cannot be substituted between the two storage domains.
    """
    import json
    if not isinstance(operation_id, str) or not _OPERATION_ID.fullmatch(operation_id):
        raise ValueError("invalid_reservation_operation_id")
    if not isinstance(job_id, str) or not _JOB_ID.fullmatch(job_id):
        raise ValueError("invalid_reservation_job_id")
    if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 128:
        raise ValueError("invalid_reservation_owner_id")
    if operation_kind not in _RESERVATION_OPERATION_KINDS:
        raise ValueError("invalid_reservation_operation_kind")
    if field_name not in _RESERVATION_OPERATION_FIELDS:
        raise ValueError("invalid_reservation_operation_field")
    values = (owner_id, operation_kind, field_name)
    if any(not isinstance(value, str) for value in values):
        raise ValueError("invalid_reservation_operation_context")
    encoded = json.dumps(
        [
            "yuki-inference-reservation-operation-v1",
            operation_id,
            owner_id,
            job_id,
            operation_kind,
            field_name,
        ],
        ensure_ascii=True,
        separators=(",", ":"),
    ).encode("ascii")
    if len(encoded) > 4000:
        raise ValueError("reservation_operation_aad_too_large")
    return encoded
