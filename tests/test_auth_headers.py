import unittest

from api.auth_headers import single_authorization_header


class SingleAuthorizationHeaderTests(unittest.TestCase):
    def test_returns_single_case_insensitive_authorization_header(self):
        self.assertEqual(
            single_authorization_header({"headers": [(b"x-trace", b"1"), (b"Authorization", b"Bearer token")]}),
            b"Bearer token",
        )

    def test_missing_authorization_header_fails_closed(self):
        self.assertIsNone(single_authorization_header({"headers": [(b"x-trace", b"1")]}))

    def test_duplicate_authorization_headers_fail_closed_in_either_order(self):
        first = (b"authorization", b"Bearer first")
        second = (b"Authorization", b"Bearer second")
        self.assertIsNone(single_authorization_header({"headers": [first, second]}))
        self.assertIsNone(single_authorization_header({"headers": [second, first]}))

    def test_non_byte_authorization_values_fail_closed(self):
        self.assertIsNone(single_authorization_header({"headers": [(b"authorization", "Bearer token")]}))

    def test_malformed_duplicate_cannot_be_hidden_by_valid_value(self):
        self.assertIsNone(single_authorization_header({"headers": [(b"authorization", b"Bearer valid"), (b"authorization", "invalid")]}))


if __name__ == "__main__":
    unittest.main()
