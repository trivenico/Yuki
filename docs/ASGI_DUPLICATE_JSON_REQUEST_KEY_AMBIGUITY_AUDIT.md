# HTTP API Accepts Ambiguous Duplicate JSON Object Keys

**Severity:** P2 — request interpretation / policy ambiguity  
**Status:** Fixed on the assessment branch; CI verification pending  
**Affected code:** `api/conversations.py`, `YukiConversationAPI._body`

## Finding

The ASGI API decoded request bodies with the default `json.loads` behavior. Python's default JSON decoder accepts duplicate object member names and silently retains the last value. The API subsequently validates exact key sets and applies security-sensitive policy checks to the resulting dictionary.

For example, a provider-selection body can contain two `confirm_cloud` members with conflicting boolean values. The server silently chooses one according to parser behavior. Although the current implementation and Python decoder consistently choose the last value, accepting conflicting representations creates parser-differential risk when requests pass through gateways, WAFs, signature validators, logging systems, or alternate client/server implementations that choose first-value or reject duplicates.

The same ambiguity affects identity and other strict request fields. This is not by itself an authentication bypass; it is a request canonicalization defect at a security-sensitive HTTP boundary.

## Remediation

The request decoder now uses an `object_pairs_hook` that rejects duplicate keys at every JSON object depth. The resulting `ValueError` follows the API's existing generic invalid-request response path. No endpoint-specific policy behavior was relaxed.

A regression test sends a login body with duplicate `username` members and asserts HTTP 400 with the generic `invalid_request` response.

## Validation

- Duplicate-key rejection added to `YukiConversationAPI._body`.
- Regression test added to `tests/test_conversation_api.py`.
- CI was triggered on the updated PR head; results are pending.
- No local test execution is claimed.
