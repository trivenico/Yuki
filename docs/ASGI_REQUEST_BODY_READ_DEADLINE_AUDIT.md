# HTTP Request Body Reads Need a Total Deadline

**Severity:** Medium (P2)  
**Area:** ASGI request-body resource exhaustion  
**Affected code:** `api/conversations.py::YukiConversationAPI._body`  
**Status:** Application-level mitigation implemented on the PR branch.

## Finding

The ASGI body reader previously bounded accumulated payload size to 24,000 bytes but awaited each `receive()` indefinitely. A client could send a request body slowly, or send an initial partial chunk and then stall. Each connection could consequently retain an ASGI task and associated server resources without completing the bounded body read.

A byte cap does not bound the time spent waiting for those bytes. Whether this is remotely exploitable depends on the ASGI server, reverse proxy, connection limits, and their request-body/read timeout configuration; no deployment-specific bypass was demonstrated.

## Remediation

The body reader now applies a single 30-second total deadline across all body chunks, rather than resetting a fresh timeout for each chunk. An expired deadline raises a dedicated timeout exception and returns HTTP 408 with a generic `request_body_timeout` response. The existing 24,000-byte cap remains in force.

A regression test patches the deadline to a short interval, simulates a stalled ASGI receive, and asserts HTTP 408.

## Deployment follow-up

The application timeout is defense in depth, not a substitute for server-level limits. Configure and verify reverse-proxy/ASGI limits for request-header size, body size, keep-alive, concurrent connections, and slow-client/request-read timeouts. This audit did not inspect a deployed ingress configuration or establish a global per-IP concurrency limit.
