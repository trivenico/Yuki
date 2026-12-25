import unittest

from core.http_auth import bearer_token_from_scope


class BearerTokenFromScopeTests(unittest.TestCase):
    def scope(self, *headers):
        return {"type": "http", "headers": list(headers)}

    def test_accepts_one_case_insensitive_bearer_header(self):
        token = "a" * 32
        self.assertEqual(bearer_token_from_scope(self.scope((b"Authorization", f"Bearer {token}".encode()))), token)

    def test_rejects_missing_duplicate_and_non_byte_values(self):
        token = b"Bearer " + b"a" * 32
        self.assertIsNone(bearer_token_from_scope(self.scope()))
        self.assertIsNone(bearer_token_from_scope(self.scope((b"authorization", token), (b"AUTHORIZATION", token))))
        self.assertIsNone(bearer_token_from_scope(self.scope((b"authorization", "Bearer " + "a" * 32))))

    def test_rejects_malformed_schemes_and_whitespace(self):
        for value in (b"Basic " + b"a" * 32, b"Bearer", b"Bearer " + b" " + b"a" * 32, b"Bearer " + b"a" * 16 + b" " + b"a" * 16, b"Bearer " + b"a" * 16 + b"\t" + b"a" * 16):
            with self.subTest(value=value):
                self.assertIsNone(bearer_token_from_scope(self.scope((b"authorization", value))))

    def test_endpoint_specific_minimum_and_maximum(self):
        short = b"Bearer " + b"a" * 19
        valid = b"Bearer " + b"a" * 20
        long = b"Bearer " + b"a" * 257
        self.assertIsNone(bearer_token_from_scope(self.scope((b"authorization", short)), min_length=20))
        self.assertEqual(bearer_token_from_scope(self.scope((b"authorization", valid)), min_length=20), "a" * 20)
        self.assertIsNone(bearer_token_from_scope(self.scope((b"authorization", long))))

    def test_invalid_bounds_are_rejected(self):
        with self.assertRaises(ValueError):
            bearer_token_from_scope({}, min_length=True)
        with self.assertRaises(ValueError):
            bearer_token_from_scope({}, min_length=10, max_length=9)


if __name__ == "__main__":
    unittest.main()
