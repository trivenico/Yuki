# Deeply Nested JSON Requests Must Not Become Server Errors

**Severity:** Low (P3)  
**Area:** ASGI request parsing  
**Affected code:** `api/conversations.py::YukiConversationAPI._body`  
**Status:** Fixed on the PR branch.

## Finding

The request body has a 24,000-byte cap, but a small JSON document can still contain enough nested arrays or objects to exceed Python's JSON decoder recursion limit. `json.loads` can raise `RecursionError` for such input.

Before remediation, `_body` translated Unicode and JSON syntax errors into `ValueError`, but did not catch `RecursionError`. The outer ASGI handler therefore returned HTTP 500 for malformed, attacker-controlled input rather than a client error. This is not evidence of code execution or an authentication bypass; it is an avoidable error-classification and robustness defect at the HTTP boundary.

## Remediation

The JSON decoding boundary now catches `RecursionError` alongside decoding and syntax errors and converts it to the existing generic invalid-request path (HTTP 400).

A regression test submits a byte-bounded login body with 1,100 nested arrays and asserts HTTP 400 with the generic `invalid_request` response.

## Residual considerations

The application-level byte limit remains the primary body-size bound. Deployment ASGI server and reverse-proxy request/header limits and read timeouts should also be configured to mitigate slow-client resource exhaustion. Those deployment settings were not changed or verified in this pass.
