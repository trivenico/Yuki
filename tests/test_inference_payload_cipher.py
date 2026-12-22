import unittest

from core.inference_payload_cipher import (
    ChunkedInferencePayloadCipher,
    PayloadCipherError,
)
from core.oauth_aead import AESGCMCredentialCipher, OAuthKeyUnavailable


class KeyProvider:
    def __init__(self):
        self.keys = {"key-v1": b"1" * 32}
        self.active = "key-v1"

    def current_key(self):
        return self.active, self.keys[self.active]

    def get_key(self, key_id):
        return self.keys[key_id]


class ChunkedInferencePayloadCipherTests(unittest.TestCase):
    def setUp(self):
        self.keys = KeyProvider()
        self.base = AESGCMCredentialCipher(self.keys)
        self.cipher = ChunkedInferencePayloadCipher(self.base)
        self.aad = b'[1,"job-123","owner-456","input"]'

    def test_round_trip_across_multiple_authenticated_chunks(self):
        payload = (b"prompt-content-" * 4000)[:60_123]
        key_id, encrypted = self.cipher.encrypt(payload, associated_data=self.aad)
        self.assertEqual(key_id, self.cipher.FORMAT_KEY_ID)
        self.assertNotIn(payload, encrypted)
        self.assertEqual(
            self.cipher.decrypt(key_id, encrypted, associated_data=self.aad),
            payload,
        )

    def test_round_trip_at_maximum_supported_size(self):
        payload = b"x" * self.cipher.MAX_PLAINTEXT_BYTES
        key_id, encrypted = self.cipher.encrypt(payload, associated_data=self.aad)
        self.assertEqual(
            self.cipher.decrypt(key_id, encrypted, associated_data=self.aad),
            payload,
        )

    def test_empty_result_is_authenticated(self):
        key_id, encrypted = self.cipher.encrypt(b"", associated_data=self.aad)
        self.assertEqual(
            self.cipher.decrypt(key_id, encrypted, associated_data=self.aad),
            b"",
        )

    def test_associated_data_is_bound_to_every_chunk(self):
        key_id, encrypted = self.cipher.encrypt(b"private prompt" * 2000, associated_data=self.aad)
        with self.assertRaises(OAuthKeyUnavailable):
            self.cipher.decrypt(key_id, encrypted, associated_data=b'[1,"other-job"]')

    def test_modified_chunk_is_rejected(self):
        key_id, encrypted = self.cipher.encrypt(b"secret" * 4000, associated_data=self.aad)
        tampered = bytearray(encrypted)
        tampered[-1] ^= 1
        with self.assertRaises(OAuthKeyUnavailable):
            self.cipher.decrypt(key_id, bytes(tampered), associated_data=self.aad)

    def test_truncated_and_trailing_envelopes_are_rejected(self):
        key_id, encrypted = self.cipher.encrypt(b"payload" * 3000, associated_data=self.aad)
        with self.assertRaises(PayloadCipherError):
            self.cipher.decrypt(key_id, encrypted[:-1], associated_data=self.aad)
        with self.assertRaises(PayloadCipherError):
            self.cipher.decrypt(key_id, encrypted + b"unexpected", associated_data=self.aad)

    def test_wrong_format_key_id_is_rejected(self):
        _, encrypted = self.cipher.encrypt(b"payload", associated_data=self.aad)
        with self.assertRaises(PayloadCipherError):
            self.cipher.decrypt("unknown-format", encrypted, associated_data=self.aad)

    def test_oversized_plaintext_is_rejected(self):
        with self.assertRaises(ValueError):
            self.cipher.encrypt(
                b"x" * (self.cipher.MAX_PLAINTEXT_BYTES + 1),
                associated_data=self.aad,
            )

    def test_missing_historical_chunk_key_fails_closed(self):
        key_id, encrypted = self.cipher.encrypt(b"private" * 3000, associated_data=self.aad)
        self.keys.keys.clear()
        with self.assertRaises(OAuthKeyUnavailable):
            self.cipher.decrypt(key_id, encrypted, associated_data=self.aad)


    def test_reservation_operation_aad_is_domain_and_record_bound(self):
        from core.inference_payload_cipher import inference_reservation_operation_aad

        base = inference_reservation_operation_aad(
            "a" * 32, "owner-1", "b" * 32, "complete", "completion_result"
        )
        self.assertEqual(
            base,
            inference_reservation_operation_aad(
                "a" * 32, "owner-1", "b" * 32, "complete", "completion_result"
            ),
        )
        variants = (
            inference_reservation_operation_aad(
                "c" * 32, "owner-1", "b" * 32, "complete", "completion_result"
            ),
            inference_reservation_operation_aad(
                "a" * 32, "owner-2", "b" * 32, "complete", "completion_result"
            ),
            inference_reservation_operation_aad(
                "a" * 32, "owner-1", "d" * 32, "complete", "completion_result"
            ),
            inference_reservation_operation_aad(
                "a" * 32, "owner-1", "b" * 32, "cancel", "reservation_secret"
            ),
        )
        self.assertEqual(len(set((base, *variants))), 5)
        self.assertTrue(base.startswith(b'["yuki-inference-reservation-operation-v1",'))

        key_id, encrypted = self.cipher.encrypt(b"private completion", associated_data=base)
        self.assertEqual(
            self.cipher.decrypt(key_id, encrypted, associated_data=base),
            b"private completion",
        )
        with self.assertRaises(OAuthKeyUnavailable):
            self.cipher.decrypt(key_id, encrypted, associated_data=variants[0])

    def test_reservation_operation_aad_rejects_invalid_context(self):
        from core.inference_payload_cipher import inference_reservation_operation_aad

        invalid = (
            ("not-an-id", "owner", "b" * 32, "complete", "completion_result"),
            ("a" * 32, "owner", "not-a-job", "complete", "completion_result"),
            ("a" * 32, "", "b" * 32, "complete", "completion_result"),
            ("a" * 32, "owner", "b" * 32, "unknown", "completion_result"),
            ("a" * 32, "owner", "b" * 32, "complete", "plaintext_result"),
            ("a" * 32, "owner", "b" * 32, [], "completion_result"),
            ("a" * 32, "owner", "b" * 32, "complete", []),
        )
        for context in invalid:
            with self.subTest(context=context):
                with self.assertRaises(ValueError):
                    inference_reservation_operation_aad(*context)


if __name__ == "__main__":
    unittest.main()
