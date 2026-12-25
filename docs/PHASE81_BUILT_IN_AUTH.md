# Phase 81 — Built-in authentication foundation

## Included

- SQLite-backed built-in accounts for local and hosted application services.
- PBKDF2-HMAC-SHA256 password hashing with per-account random salts (default 600,000 iterations; lower bound 100,000).
- Opaque random session tokens; only SHA-256 token digests are stored.
- Session expiry and explicit revocation; disabled accounts lose access to existing sessions.
- Generic login failures and configurable persistent failed-login lockout.
- Least-privilege user, operator, and admin permission sets.
- One-time first-admin bootstrap and a trusted resolver adapter for workflow approval.
- Tests for account bootstrap, privilege boundaries, session storage/revocation, lockout, disabled users, validation, and approval identity.

## Security and deployment contract

This is a framework-independent authentication service, **not a complete HTTP login server**. It intentionally does not add public self-registration endpoints, browser cookies, CSRF/origin enforcement, password reset, MFA, email verification, or account recovery. A hosted web/API integration must put this service behind HTTPS, extract bearer tokens or session cookies in trusted middleware, set cookies Secure, HttpOnly, and SameSite=Strict where cookies are used, implement CSRF/origin checks for cookie-authenticated mutations, rate-limit at the edge, and never trust client-supplied roles or user IDs. Do not expose create_account as an unrestricted public endpoint without an explicit registration policy.

For local use, keep the SQLite database in Yuki's private data directory and restrict filesystem permissions. On POSIX, the shared SQLite path guard requires a user-owned private parent directory and creates or tightens a regular database file to owner-only mode; it rejects symlinks and hard links. WAL/SHM sidecars are contained by that private directory. Windows ACL enforcement is not performed by this helper: deployments must use a user-private profile directory with inherited restrictive ACLs and verify those ACLs during installation. This is defense in depth, not encryption or protection from other processes running as the same OS user. The repository ignores `*.sqlite3`, `*.sqlite3-wal`, and `*.sqlite3-shm`; private database files must never be committed.\n\nFor a consistent live backup, use SQLite's online backup API (`sqlite3.Connection.backup`) rather than copying only the main database file while WAL mode is active. Store the backup outside the repository with the same or stronger filesystem protections, encrypt it using the deployment's approved backup mechanism, and restrict access to the recovery operator. Test restores in an isolated directory. Before a restored database is returned to service, revoke every restored session (for example, in a transaction, set `revoked_at` on all rows in `auth_sessions`) because a backup can predate a later logout or account disablement. Keep the original database untouched until the restored service has been verified. Never include passwords, session tokens, hashes, or database contents in support logs. The first-admin bootstrap is permitted only when no account exists; protect the first invocation and credentials as an operator action.

## Workflow approval integration

Use workflow_principal_resolver(auth_service) as the principal_resolver passed to WorkflowApprovalService. The request context must be the session token extracted by trusted transport middleware. Do not pass a username, role, permission list, or actor ID supplied by a request body.

## Current limitations

- No HTTP framework/server exists in the current terminal-first runtime; this phase deliberately avoids introducing an unrequested web framework.
- Password change/reset, MFA, account recovery, session listing, and audit-event integration remain future work.
- The module supports both deployment modes at the service layer, but a hosted web/API must supply the transport security boundary described above.
