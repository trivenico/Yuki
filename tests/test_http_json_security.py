import unittest

from api.conversations import YukiConversationAPI
from api.evaluations import AuthenticatedEvaluationAPI
from api.income import AuthenticatedIncomeOpportunityAPI
from api.inference import AuthenticatedInferenceAPI
from api.oauth_authorization import AuthenticatedOAuthAuthorizationAPI


class DuplicateJSONKeyRejectionTests(unittest.IsolatedAsyncioTestCase):
    async def _assert_rejected(self, decoder):
        delivered = False
        async def receive():
            nonlocal delivered
            if delivered:
                return {"type": "http.request", "body": b"", "more_body": False}
            delivered = True
            return {"type": "http.request", "body": b'{"enabled":true,"enabled":false}', "more_body": False}
        with self.assertRaises(ValueError):
            await decoder(receive)

    async def test_authenticated_api_body_decoders_reject_duplicate_keys(self):
        for decoder in (
            YukiConversationAPI._body,
            AuthenticatedEvaluationAPI._body,
            AuthenticatedIncomeOpportunityAPI._body,
            AuthenticatedInferenceAPI._body,
            AuthenticatedOAuthAuthorizationAPI._body,
        ):
            with self.subTest(decoder=decoder.__qualname__):
                await self._assert_rejected(decoder)


if __name__ == "__main__":
    unittest.main()
