"""Strict JSON and byte-budget tests for the shared ASGI body reader."""
import asyncio
import unittest

from api.request_body import RequestBodyTooLarge, read_json_object


def _reader_for(chunks):
    events = [
        {"type": "http.request", "body": chunk, "more_body": index < len(chunks) - 1}
        for index, chunk in enumerate(chunks)
    ]

    async def receive():
        if events:
            return events.pop(0)
        return {"type": "http.disconnect"}

    return receive


class RequestBodyReaderTests(unittest.TestCase):
    def read_body(self, chunks, maximum=1024):
        return asyncio.run(read_json_object(_reader_for(chunks), maximum))

    def test_reads_split_utf8_json_object(self):
        self.assertEqual(
            self.read_body([b'{"name":"Y', b'uki","enabled":true}']),
            {"name": "Yuki", "enabled": True},
        )

    def test_rejects_duplicate_top_level_member(self):
        with self.assertRaisesRegex(ValueError, "invalid JSON"):
            self.read_body([b'{"role":"user","role":"admin"}'])

    def test_rejects_duplicate_nested_member(self):
        with self.assertRaisesRegex(ValueError, "invalid JSON"):
            self.read_body([b'{"metadata":{"scope":"read","scope":"admin"}}'])

    def test_rejects_non_finite_json_constants(self):
        for body in (b'{"value":NaN}', b'{"value":Infinity}', b'{"value":-Infinity}'):
            with self.subTest(body=body), self.assertRaisesRegex(ValueError, "invalid JSON"):
                self.read_body([body])

    def test_rejects_body_over_budget_across_chunks(self):
        with self.assertRaises(RequestBodyTooLarge):
            self.read_body([b'{"value":', b'"123456"}'], maximum=12)

    def test_rejects_non_object_json(self):
        with self.assertRaisesRegex(ValueError, "JSON body must be an object"):
            self.read_body([b'[1,2,3]'])

    def test_rejects_invalid_byte_budget_type(self):
        for maximum in (True, -1, 1.5):
            with self.subTest(maximum=maximum), self.assertRaises(ValueError):
                asyncio.run(read_json_object(_reader_for([b"{}"]), maximum))

    def test_rejects_unexpected_asgi_receive_event(self):
        async def receive():
            return {"type": "http.response.body", "body": b"{}"}

        with self.assertRaisesRegex(ValueError, "invalid ASGI request event"):
            asyncio.run(read_json_object(receive, 1024))

    def test_rejects_non_boolean_more_body_flag(self):
        async def receive():
            return {"type": "http.request", "body": b"{}", "more_body": "false"}

        with self.assertRaisesRegex(ValueError, "continuation flag"):
            asyncio.run(read_json_object(receive, 1024))


if __name__ == "__main__":
    unittest.main()
