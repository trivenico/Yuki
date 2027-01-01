import unittest

from skills.web_skill import WebSkill, WebSkillError


def _record(address):
    return (None, None, None, None, (address, 443))


class _Response:
    status = 200

    def __init__(self, body=b"hello from trusted host", content_type="text/plain; charset=utf-8"):
        self.body = body
        self.content_type = content_type

    def getheader(self, name, default=""):
        return self.content_type if name.lower() == "content-type" else default

    def read(self, size):
        return self.body[:size]


class _Connection:
    def __init__(self, host, address, response=None, **kwargs):
        self.host, self.address = host, address
        self.response = response or _Response()
        self.request_args = None
        self.closed = False

    def request(self, method, target, headers):
        self.request_args = (method, target, headers)

    def getresponse(self):
        return self.response

    def close(self):
        self.closed = True


class WebSkillTests(unittest.TestCase):
    def _skill(self, *, response=None, addresses=None, connections=None):
        connections = connections if connections is not None else []
        records = addresses if addresses is not None else ["8.8.8.8"]

        def factory(host, address, **kwargs):
            connection = _Connection(host, address, response=response, **kwargs)
            connections.append(connection)
            return connection

        return WebSkill(
            allowed_hosts={"docs.example.com"},
            resolver=lambda *args, **kwargs: [_record(value) for value in records],
            connection_factory=factory,
        )

    def test_connects_to_exact_public_ip_that_was_validated(self):
        connections = []
        skill = self._skill(connections=connections)
        result = skill.execute("https://docs.example.com/guide?q=1")
        self.assertEqual(result["text"], "hello from trusted host")
        self.assertEqual(connections[0].address, "8.8.8.8")
        self.assertEqual(connections[0].request_args[1], "/guide?q=1")
        self.assertTrue(connections[0].closed)

    def test_rejects_mixed_public_and_private_dns_answers_before_connecting(self):
        connections = []
        skill = self._skill(addresses=["8.8.8.8", "127.0.0.1"], connections=connections)
        with self.assertRaisesRegex(WebSkillError, "non-public"):
            skill.execute("https://docs.example.com/")
        self.assertEqual(connections, [])

    def test_rejects_ipv4_mapped_private_ipv6_answer(self):
        skill = self._skill(addresses=["::ffff:127.0.0.1"])
        with self.assertRaisesRegex(WebSkillError, "non-public"):
            skill.execute("https://docs.example.com/")

    def test_rejects_redirect_and_always_closes_connection(self):
        class Redirect(_Response):
            status = 302

        connections = []
        skill = self._skill(response=Redirect(), connections=connections)
        with self.assertRaisesRegex(WebSkillError, "Redirects"):
            skill.execute("https://docs.example.com/")
        self.assertTrue(connections[0].closed)

    def test_rejects_malformed_port_without_leaking_parser_exception(self):
        skill = self._skill()
        with self.assertRaises(WebSkillError):
            skill.execute("https://docs.example.com:invalid/")

    def test_rejects_non_allowlisted_host_before_dns(self):
        called = []
        skill = WebSkill(
            allowed_hosts={"docs.example.com"},
            resolver=lambda *args, **kwargs: called.append(args) or [_record("8.8.8.8")],
            connection_factory=lambda *args, **kwargs: self.fail("must not connect"),
        )
        with self.assertRaisesRegex(WebSkillError, "allow-list"):
            skill.execute("https://other.example.com/")
        self.assertEqual(called, [])

    def test_rejects_oversized_response(self):
        skill = self._skill(response=_Response(body=b"x" * 100))
        skill.max_bytes = 10
        with self.assertRaisesRegex(WebSkillError, "size limit"):
            skill.execute("https://docs.example.com/")

    def test_rejects_non_text_content_type(self):
        skill = self._skill(response=_Response(content_type="application/octet-stream"))
        with self.assertRaisesRegex(WebSkillError, "HTML or plain-text"):
            skill.execute("https://docs.example.com/")

    def test_html_scripts_and_whitespace_are_removed(self):
        skill = self._skill(response=_Response(
            body=b"<html><script>secret()</script><p>Hello</p>   world</html>",
            content_type="text/html; charset=utf-8",
        ))
        self.assertEqual(skill.execute("https://docs.example.com/")["text"], "Hello world")

    def test_invalid_allowlist_entries_are_rejected(self):
        for value in (None, "docs.example.com", [""], ["."], ["docs.example.com/path"]):
            with self.subTest(value=value), self.assertRaises(ValueError):
                WebSkill(allowed_hosts=value)


if __name__ == "__main__":
    unittest.main()
