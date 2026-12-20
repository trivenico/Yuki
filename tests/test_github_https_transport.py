import unittest

from core.github_https_transport import GitHubHTTPSJSONTransport


class FakeResponse:
    def __init__(self, raw):
        self.raw = raw
    def __enter__(self):
        return self
    def __exit__(self, *args):
        return False
    def read(self, limit):
        return self.raw[:limit]


class FakeOpener:
    def __init__(self, raw=b'{"ok": true}'):
        self.raw = raw
        self.request = None
        self.timeout = None
    def open(self, request, timeout):
        self.request = request
        self.timeout = timeout
        return FakeResponse(self.raw)


class GitHubHTTPSJSONTransportTests(unittest.TestCase):
    def test_sends_bounded_https_request_and_optional_bearer_token(self):
        opener = FakeOpener()
        transport = GitHubHTTPSJSONTransport(
            token="github-token-value", timeout_seconds=7, opener=opener,
        )
        self.assertEqual(transport("https://api.github.com/repos/example/skills/commits/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"), {"ok": True})
        self.assertEqual(opener.timeout, 7)
        self.assertEqual(opener.request.get_method(), "GET")
        self.assertEqual(opener.request.get_header("Authorization"), "Bearer github-token-value")
        self.assertEqual(opener.request.get_header("Accept"), "application/vnd.github+json")

    def test_rejects_non_github_or_non_https_urls(self):
        transport = GitHubHTTPSJSONTransport(opener=FakeOpener())
        for url in [
            "http://api.github.com/repos/example/skills",
            "https://evil.example/repos/example/skills",
            "https://user@api.github.com/repos/example/skills",
            "https://api.github.com:444/repos/example/skills",
            "https://api.github.com/repos/example/skills/commits/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa?access_token=x",
            "https://api.github.com/user",
            "https://api.github.com/repos/../skills/commits/" + "a" * 40,
            "https://api.github.com/repos/example/skills/commits/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/../../user",
            "https://api.github.com/repos/example/skills/commits/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/issues/1",
            "https://api.github.com:bad/repos/example/skills",
        ]:
            with self.subTest(url=url), self.assertRaisesRegex(ValueError, "url_rejected"):
                transport(url)

    def test_rejects_oversized_invalid_and_non_object_json(self):
        with self.assertRaisesRegex(ValueError, "response_too_large"):
            GitHubHTTPSJSONTransport(max_response_bytes=1024, opener=FakeOpener(b" " * 1025))(
                "https://api.github.com/repos/example/skills/commits/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
            )
        with self.assertRaisesRegex(ValueError, "json_invalid"):
            GitHubHTTPSJSONTransport(opener=FakeOpener(b"not-json"))(
                "https://api.github.com/repos/example/skills/commits/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
            )
        with self.assertRaisesRegex(ValueError, "object_required"):
            GitHubHTTPSJSONTransport(opener=FakeOpener(b"[]"))(
                "https://api.github.com/repos/example/skills/commits/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
            )

    def test_rejects_invalid_token_and_transport_bounds(self):
        for kwargs in [
            {"token": "bad token"},
            {"token": "bad" + chr(13) + chr(10) + "header"},
            {"timeout_seconds": 0},
            {"max_response_bytes": 10},
        ]:
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                GitHubHTTPSJSONTransport(**kwargs)


if __name__ == "__main__":
    unittest.main()
