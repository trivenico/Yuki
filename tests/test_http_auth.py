import unittest

from core.http_auth import bearer_token_from_scope


class BearerHeaderTests(unittest.TestCase):
    def scope(self, headers):
        return {"type": "http", "headers": headers}

    def test_accepts_one_well_formed_bearer_header(self):
        self.assertEqual(
            bearer_token_from_scope(self.scope([
                (b"authorization", b"Bearer abcdefghijklmnopqrstuvwxyz012345"),
            ])),
            "abcdefghijklmnopqrstuvwxyz012345",
        )

    def test_rejects_duplicate_headers_even_when_values_match(self):
        header = (b"authorization", b"Bearer abcdefghijklmnopqrstuvwxyz012345")
        self.assertIsNone(bearer_token_from_scope(self.scope([header, header])))

    def test_rejects_malformed_or_ambiguous_values(self):
        for value in (
            b"Basic abcdefghijklmnopqrstuvwxyz012345",
            b"Bearer",
            b"Bearer ",
            b"Bearer abcdefghijklmnopqrstuvwxyz012345 ",
            b"Bearer abcdefghijklmnopqrstuvwxyz 012345",
            b"Bearer abcdefghijklmnopqrstuvwxyz012345\xff",
            b"Bearer short",
            b"Bearer " + b"x" * 257,
        ):
            with self.subTest(value=value):
                self.assertIsNone(bearer_token_from_scope(self.scope([
                    (b"authorization", value),
                ])))

    def test_ignores_non_authorization_headers(self):
        self.assertIsNone(bearer_token_from_scope(self.scope([
            (b"x-authorization", b"Bearer abcdefghijklmnopqrstuvwxyz012345"),
        ])))


if __name__ == "__main__":
    unittest.main()
