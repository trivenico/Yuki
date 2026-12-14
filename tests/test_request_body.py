import unittest

from api.request_body import RequestBodyTooLarge, read_json_object


class RequestBodyParserTests(unittest.IsolatedAsyncioTestCase):
    async def _read(self, messages, limit=128):
        iterator = iter(messages)

        async def receive():
            try:
                return next(iterator)
            except StopIteration:
                return {"type": "http.disconnect"}

        return await read_json_object(receive, limit)

    async def test_reads_chunked_utf8_json_object(self):
        result = await self._read([
            {"type": "http.request", "body": b'{"name":', "more_body": True},
            {"type": "http.request", "body": b'"Yuki"}', "more_body": False},
        ])
        self.assertEqual(result, {"name": "Yuki"})

    async def test_accepts_exact_byte_limit_and_rejects_over_limit(self):
        self.assertEqual(await self._read([
            {"type": "http.request", "body": b'{"a":1}', "more_body": False},
        ], limit=7), {"a": 1})
        with self.assertRaises(RequestBodyTooLarge):
            await self._read([
                {"type": "http.request", "body": b'{"a":1}', "more_body": True},
                {"type": "http.request", "body": b' ', "more_body": False},
            ], limit=7)

    async def test_rejects_duplicate_keys_and_non_object_json(self):
        for payload in (b'{"role":"user","role":"admin"}', b'[]', b'null', b'NaN'):
            with self.subTest(payload=payload):
                with self.assertRaises(ValueError):
                    await self._read([
                        {"type": "http.request", "body": payload, "more_body": False},
                    ])

    async def test_rejects_invalid_utf8_and_disconnect(self):
        with self.assertRaises(ValueError):
            await self._read([
                {"type": "http.request", "body": b'{"x":"\xff"}', "more_body": False},
            ])
        with self.assertRaises(ValueError):
            await self._read([{"type": "http.disconnect"}])

    async def test_rejects_invalid_limit_and_unexpected_asgi_message(self):
        async def receive():
            return {"type": "http.request", "body": b"{}", "more_body": False}

        for invalid in (True, 0, -1, 1.5):
            with self.subTest(limit=invalid):
                with self.assertRaises(ValueError):
                    await read_json_object(receive, invalid)

        with self.assertRaises(ValueError):
            await self._read([{"type": "websocket.receive"}])


if __name__ == "__main__":
    unittest.main()
