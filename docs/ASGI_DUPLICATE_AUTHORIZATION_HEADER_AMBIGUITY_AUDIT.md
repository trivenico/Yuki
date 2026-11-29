# Duplicate Authorization Headers Are Silently Resolved by Ordering

**Severity:** Low (P3)  
**Area:** ASGI bearer authentication parsing  
**Affected code:** `api/conversations.py::YukiConversationAPI._principal`  
**Status:** Fixed on the PR branch; no proxy bypass was demonstrated.

## Summary

The ASGI principal resolver converts the raw header sequence into a dictionary:

```python
headers = {
    key.lower(): value for key, value in scope.get("headers", [])
    if isinstance(key, bytes) and isinstance(value, bytes)
}
authorization = headers.get(b"authorization", b"").decode("latin-1")
```

ASGI scopes preserve headers as a sequence and can contain repeated names. The dictionary comprehension silently overwrites an earlier `Authorization` value with the last one. The resolver then authenticates whichever bearer token happens to survive that conversion.

## Impact

A request containing multiple `Authorization` fields is ambiguous. The application chooses the last value, while a reverse proxy, middleware, WAF, or other HTTP component may reject duplicates, combine them, or choose a different occurrence. If components disagree, authentication and access-control decisions can differ across the request path.

No direct authentication bypass is established from the application code alone. The default web launcher binds to loopback, and remote access is intended to use a separately secured private reverse proxy, so exploitability depends on the actual proxy/middleware chain.

## Recommended remediation

- Count case-insensitive `Authorization` fields before parsing.
- Reject requests containing anything other than exactly one Authorization field (or none for unauthenticated routes).
- Reject malformed bearer syntax, including embedded whitespace or comma-combined credentials, rather than attempting to recover a token.
- Add ASGI-level tests for duplicate fields in both orders, mixed casing, and comma-combined values; every ambiguous form should fail closed.

## Scope and confidence

The last-value-wins behavior is directly visible in the resolver. The cross-component differential is a plausible deployment risk, not a demonstrated bypass. No tests or CI were run in this audit pass.


## Remediation applied

`YukiConversationAPI._principal` now counts case-insensitive ASGI Authorization fields and rejects requests containing more than one, before bearer parsing. Requests with no Authorization field continue to fail authentication on protected routes and remain usable by public routes.

Regression coverage sends duplicate fields in both credential orders and with mixed header casing; both requests must return HTTP 401. This closes the application-side last-value-wins behavior. Deployment proxy behavior still needs to be validated independently.
