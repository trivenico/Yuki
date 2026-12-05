# Remote owner device authorization

## Status

The optional owner-device API adapter is implemented and mounted only when explicitly configured. The current implementation includes:

- Public, source-rate-limited enrollment at `POST /v1/owner-device/authorizations/begin`.
- Authenticated owner approval and denial routes.
- Public, source-rate-limited Ed25519 redemption at `POST /v1/owner-device/authorizations/redeem`; the access token is returned once and only its hash is persisted.
- Status-only device polling.
- Authenticated owner grant listing and explicit-confirmation grant revocation.
- Transactional, owner-scoped, append-only audit events for grant issuance and owner revocation; raw credentials and private key material are excluded.
- Separate transactional, owner-scoped, append-only decision events for browser approval and denial. Failed unauthenticated proofs are rejected without persisting attacker-controlled audit rows.
- Grant-bound, one-time challenge issuance at `POST /v1/owner-device/grants/challenge`.
- A signed, read-only remote device inventory operation at `GET /v1/devices`, limited to the server-owned `devices:read` scope and an allow-listed response projection.
- Browser-session requests to `GET /v1/devices` continue to the existing session-authenticated API. Requests presenting bearer or proof headers enter the signed protocol and fail closed; they never fall back to browser-session authentication.

The remote-device flow is **not yet production-ready**. A Windows Credential Manager-backed Ed25519 key-store adapter and crash-recoverable local enrollment-key lifecycle exist, but the desktop owner-enrollment/bootstrap composition, persistent owner-grant credential lifecycle, real Windows runtime validation, refresh-token lifecycle, signed remote device mutations, OCI/Windows end-to-end validation, and operational abuse monitoring remain incomplete. The optional server adapter requires explicit runtime configuration and a canonical HTTPS server origin.

The current signed operation is read-only. Challenge verification consumes the challenge transactionally, but a later side effect in another database transaction is not atomic with grant revocation. Do not add remote mutations until authorization and mutation share a proven transaction boundary or a separately reviewed idempotent reconciliation protocol. The existing authenticated browser-session device-revocation route remains separate.


### Agent signing-key rotation implementation

The owner-scoped agent identity registry now supports a two-key Ed25519
rotation flow. The owner first authorizes creation of a short-lived challenge
(maximum ten minutes). Both the currently active key and the pre-registered
replacement key must sign the same domain-separated canonical payload, which
binds the owner, agent, old key ID, new key ID, and one-time challenge. The
owner must explicitly confirm completion. Challenge consumption, old-key
retirement, new-key activation, and an append-only rotation audit event commit
in one SQLite transaction. Invalid proofs do not consume the challenge; a
successful rotation does. The ordinary activation method refuses to replace
an active key.

New specialist delegation verification resolves only the currently active key.
Retired keys remain available through the general historical key resolver, but
the worker delegation verifier no longer accepts them for new task execution.
Revoking either key also cancels pending rotations that reference it, preventing
a revoked replacement from leaving a stale challenge that blocks later rotation. Revocation is also recorded in a separate append-only
owner/agent/key/actor audit table; database triggers reject event updates and
deletes, and the key-state change, pending-challenge cancellation, and audit
record commit in one transaction.

This is currently a registry-level capability, not yet an exposed Windows or
remote-owner API workflow. The desktop key store, owner UI/session flow, server
deployment, key recovery UX, and end-to-end Windows/OCI validation still need
integration before operational use. Compromise recovery without the old key
requires a separate owner-controlled recovery protocol and is not provided by
this two-key rotation flow.

### Windows key-storage security boundary

The current `WindowsDeviceSigningKeyStore` uses the explicitly selected Windows
Credential Manager backend to persist an Ed25519 private-key seed as a generic
credential. This provides operating-system-managed, user-context-protected
storage at rest; it is **not** a non-exportable CNG/TPM key. The application
retrieves the credential into its process when signing, so malware running as
the same Windows user or code execution inside Yuki can potentially obtain the
key material. The current adapter exposes a signer callback rather than a
private-key export API, but that API boundary is not hardware isolation.

Do not describe this implementation as TPM-backed, hardware-attested, or
non-exportable. A future CNG/TPM-backed signer should keep private key material
inside the platform cryptographic provider and expose only sign/public-key
operations. Native Windows integration tests and a threat-model review are
required before enabling remote owner administration.

The protocol design notes below are historical requirements; the implemented
routes and current rollout status are listed in the status section above.

## Goal

Allow the single human owner to authorize a trusted Yuki desktop installation to administer that owner's Yuki devices on one explicitly selected Yuki server. The desktop receives a narrowly scoped, independently revocable credential. It must never reuse or forward its local desktop session.

This flow is for owner administration from a desktop client. Inference workers continue to use their separate Ed25519 device-proof protocol; an owner grant is not a substitute for worker identity or signed delegation.

## Trust boundaries and invariants

- The server origin is explicit and immutable for the lifetime of an authorization transaction. Credentials are scoped to that origin and must never be sent to another host after redirects.
- The server's authenticated browser session is the only source of owner identity. The client cannot submit an owner ID, username, role, or permission set.
- The browser approval page displays the requesting client name, server origin, requested scopes, public-key fingerprint, expiry, and a clear deny action.
- Approval requires an authenticated owner session and an explicit confirmation action. Login alone, opening the verification page, polling, or silence is not approval.
- The desktop creates its signing key locally in the OS credential store before requesting authorization. Only the public key and its fingerprint leave the desktop.
- Authorization is bound to that public key. A copied device code without the corresponding private key cannot redeem or use the grant.
- Access tokens are opaque, high-entropy, short-lived, stored server-side only as hashes, and accepted only with proof signed by the bound key.
- Refresh tokens, if supported, rotate on every use. Reuse of a previous refresh token revokes the token family.
- Grants are independently revocable by the owner and by the client. Revocation takes effect before any subsequent privileged operation.
- Every approval, denial, token issuance, refresh, failed proof, and revocation is audit logged without storing raw codes, tokens, or private key material.
- Rate limits apply by source network, authorization transaction, owner, and public-key fingerprint. Per-device limits alone are not sufficient for a public endpoint.
- No account creation, tenant selection, organization role, or multi-owner administration is introduced.

## Protocol contract and implementation notes

The API names below are proposed and are not implemented by this document.

### 1. Begin authorization

The desktop generates an Ed25519 keypair in the platform credential store and sends a request to the configured server:

`POST /v1/owner/device-authorizations`

The request includes a bounded display name, a 32-byte public key, and the exact requested scope set. The server returns:

- a high-entropy `device_code` (secret; client keeps it only in memory),
- a short human-enterable `user_code`,
- a same-origin `verification_uri`,
- `expires_in` and a minimum `interval`.

The server stores only hashes of both codes, the public-key fingerprint, normalized origin, requested scopes, creation/expiry timestamps, and pending status. User codes must be short-lived, single-transaction, rate-limited, and resistant to online guessing. The server must not disclose whether an arbitrary user code exists.

### 2. Owner approval in browser

The desktop opens the returned same-origin verification URI. The browser requires a normal server owner session and asks the owner to enter or confirm the user code.

The confirmation screen displays:
- requesting client name;
- canonical server origin;
- public-key fingerprint (with a way to compare it to the desktop);
- exact requested permissions in plain language;
- expiry and a deny action.

The owner explicitly approves or denies. The server derives the owner principal from the authenticated browser session and atomically transitions the authorization transaction from pending to approved or denied. Approval binds the grant to that owner and cannot be transferred.

### 3. Poll and redeem

The desktop polls:

`POST /v1/owner/device-authorizations/token`

It submits the device code and a fresh Ed25519 proof over a domain-separated canonical request containing the transaction identifier, server origin, HTTP method/path, request-body digest, timestamp, and nonce.

Pending responses include a retry interval. Polling too quickly increases the interval or returns a rate-limit response. Expired, denied, consumed, mismatched, and unknown codes return indistinguishable external errors.

On approval, the server atomically consumes the device code and issues a short-lived access token bound to the public-key fingerprint. The token is returned once and persisted by the desktop only in the OS credential store. The server stores only a token hash and grant metadata.

### 4. Use the owner grant

Every owner-administration request must include:
- the opaque access token;
- the bound key identifier;
- a fresh one-time server challenge;
- an Ed25519 signature over the method, exact path, canonical body digest, token identifier, challenge identifier, and server origin.

The server verifies token hash, expiry, revocation, scope, key binding, challenge freshness and single use, signature, and owner binding before executing the operation. It rechecks grant status inside the same transaction as sensitive state changes where practical.

Initial scopes should be limited to:
- `devices:read`
- `devices:pair`
- `devices:revoke`

Do not grant conversation access, arbitrary API administration, task execution, owner-account changes, or key export. Add a scope only with a concrete UI action and a separate threat review.

### 5. Refresh and revoke

Prefer short access-token lifetimes. If refresh is necessary, rotate refresh tokens transactionally, retain token-family lineage, and revoke the family on replay. Owner UI lists active grants with client name, origin, public-key fingerprint, scopes, creation/last-use/expiry timestamps, and revoke action.

Revoking a grant invalidates its access and refresh tokens immediately. Device revocation remains a separate operation and invalidates worker authentication challenges. Revoking a device must not silently revoke or transfer an owner grant unless the binding policy explicitly says so.

## Persistence and concurrency

Use a dedicated authorization-grant store, not desktop `auth.sqlite3` and not the device-pairing token table. Required state includes:
- authorization transaction ID and hashed device/user codes;
- owner ID (only after browser approval);
- canonical server origin;
- public key and fingerprint;
- requested and approved scopes;
- transaction state and version;
- created, approved, consumed, expires, last-polled timestamps;
- token-family identifiers and hashed token values;
- revocation timestamp and reason.

Use SQLite transactions with `BEGIN IMMEDIATE` for single-use approval, redemption, refresh rotation, and revocation. Enforce valid state transitions and immutable binding fields with constraints/triggers. A transaction may transition only from pending to approved/denied/expired, and an approved device code may be redeemed once.

## Desktop and Windows requirements

- Use Windows Credential Manager through the existing explicit Windows key-store provider; never fall back to plaintext files or environment variables.
- Store the owner grant separately from the device signing key and from local desktop login state.
- Bind the grant to the server origin and public-key fingerprint. A changed origin requires a new authorization.
- On logout, clear in-memory access tokens. Do not silently delete a still-valid grant unless the owner selected disconnect/revoke.
- On Credential Manager failure, fail closed and explain that remote administration is unavailable.
- Serialize pending-key creation, binding, recovery, and deletion within the desktop process; the current key-store lock is process-local, so concurrent Yuki desktop instances must remain unsupported until a Windows named-mutex or equivalent cross-process lease is implemented.
- Treat key rotation as incomplete: do not replace a bound signing key locally until the server has an authenticated, owner-approved public-key rotation protocol with overlap/recovery semantics. A new local key alone does not rotate the server identity.
- Do not log codes, tokens, authorization headers, signatures, or private key bytes.

## Required tests before enabling

- Unknown, expired, denied, consumed, malformed and brute-forced user/device codes.
- User-code collisions and concurrent approval/redeem races.
- Cross-owner approval, token use and grant listing isolation.
- Origin mismatch, redirect attempts, host confusion and wrong-key proof.
- Wrong scope, scope escalation, revoked grant and expired token.
- Challenge replay, signature replay, stale timestamp and altered method/path/body.
- Refresh rotation, refresh replay and token-family revocation.
- Revocation racing with a privileged operation.
- Credential-store unavailable, interrupted enrollment and restart recovery.
- No raw secret values in database rows, API responses, logs, traces or audit events.
- End-to-end Windows and OCI integration tests using the real production auth composition.

## Rollout gates

1. Implement store and state-machine tests.
2. Implement authenticated browser approval and anti-CSRF protection.
3. Implement public begin/poll endpoints with network and transaction rate limits.
4. Implement key-bound token issuance, proof verification, refresh and revocation.
5. Add the owner-grant management UI and Windows credential-store integration.
6. Wire the production application composition and explicitly use the single-owner auth service.
7. Verify OCI TLS, trusted proxy/client-IP handling, database persistence, backup/restore and audit retention.
8. Run all exact-head CI checks and Windows integration tests.
9. Enable behind a disabled-by-default feature flag; no automatic migration or token issuance.

Until all gates pass, remote device administration must continue to use an already authenticated owner session through the server's supported owner interface. Local desktop authentication is not remote owner authorization.


## Canonical proof format (normative requirement)

The current store implementation defines the request-proof format in
`OwnerDeviceAuthorizationStore.request_proof_bytes`. The server-issued
challenge supplies the nonce; clients must not invent or replace it. The
server reconstructs the signed payload from the persisted challenge and the
actual request.

The current version-1 canonical UTF-8 JSON object contains exactly these keys,
sorted lexicographically and serialized without insignificant whitespace,
using UTF-8, no NaN/Infinity, and no duplicate keys:

- `version`: integer protocol version (`1`);
- `domain`: fixed string `YUKI-OWNER-GRANT-REQUEST-ED25519`;
- `server_origin`: normalized HTTPS origin from deployment configuration;
- `grant_id`: opaque grant identifier;
- `challenge_id`: server-issued single-use challenge identifier;
- `nonce`: server-issued nonce returned with that challenge, encoded as
  unpadded base64url;
- `issued_at`: challenge issue time as UTC Unix seconds;
- `method`: uppercase HTTP method;
- `path`: canonical ASCII origin-form path, without query or fragment;
- `body_sha256`: lowercase hexadecimal SHA-256 of the exact request body;
- `required_scope`: exact scope bound to the challenge.

The Ed25519 signature covers the canonical UTF-8 bytes prefixed by the fixed
byte domain separator `YUKI-OWNER-GRANT-REQUEST-ED25519\\x00`. The
implementation does not currently include a separate `token_id` field or
client-generated nonce. Do not implement a desktop signer from an earlier,
different draft of this format; use the store's canonical helper as the
protocol source of truth until a versioned client SDK is added.

Reject duplicate JSON keys, invalid UTF-8, non-canonical path encodings,
unexpected content types, oversized bodies, and any mismatch between the
signed body digest and the exact bytes received. Derive external origin only
from fixed deployment configuration, never arbitrary `Host` or forwarded
headers.

Challenge verification consumes the challenge in one SQLite write
transaction. This alone does not make a subsequent operation in another
transaction atomic with revocation. Protected mutations must share an
authorization transaction or use an explicit idempotency/reconciliation
protocol; do not claim cross-database atomicity.

## Token and refresh details

- Generate tokens with a cryptographically secure random generator and at least 256 bits of entropy. Use distinct token types and prefixes only as parsing hints, never as authorization.
- Store a keyed hash (HMAC with a server-held pepper) or a strong one-way hash of each opaque token; never store the raw token. Keep the pepper outside the grant database.
- Bind every token record to one grant, owner, public-key fingerprint, exact server origin, approved scopes, creation time, expiry, and revocation state.
- Access tokens are short-lived (target 5–10 minutes); do not extend an access token's expiry during use.
- If refresh tokens are introduced, issue them only after a fresh proof-of-possession check. Rotate the refresh token and update its predecessor state in one transaction. A second use of a rotated token revokes the entire grant family and emits a security audit event.
- The browser approval must not return an access or refresh token. Only the desktop's proof-bound redemption can receive the one-time token response.
- A grant's approved scopes may be equal to or narrower than the requested scopes, never broader. Reject unknown scopes instead of silently accepting them.




### Poll source-rate-limit privacy and reverse-proxy constraints

The current poll limiter canonicalizes the ASGI transport peer IP and stores its
unsalted SHA-256 digest for a rolling 60-second window. This is **pseudonymization,
not anonymization**: IP addresses have a small enough search space that an
unsalted digest can be enumerated, especially for IPv4. The short retention
window limits exposure but does not make the digest irreversible. Treat this
SQLite table as security-sensitive operational data, restrict database access,
and do not describe these digests as anonymous or unrecoverable.

The limiter deliberately does not trust `X-Forwarded-For`, `Forwarded`, or
other client-supplied forwarding headers. When deployed behind a reverse proxy,
the ASGI transport peer may therefore be the proxy address; all clients behind
that proxy can share one source quota. Until a trusted-proxy boundary is
implemented and configured, enforce per-client abuse limits at the trusted
edge and size the application source quota for the proxy topology. Never solve
this by accepting arbitrary forwarding headers in the application.

## Implementation status (2026-12-05)

The hosted ASGI composition now requires `SingleOwnerAuthService` rather than the general multi-account `BuiltInAuthService`. This makes the one-human-owner policy an enforced runtime boundary, not just a product convention. The composition tests now use the single-owner service and include a regression test proving a general multi-account auth service is rejected. The web launcher bootstraps the first owner through `YUKI_BOOTSTRAP_OWNER_USERNAME` and `YUKI_BOOTSTRAP_OWNER_PASSWORD`; the Windows desktop launcher/session manager and CLI first-run path also use `SingleOwnerAuthService`. Existing databases containing multiple accounts fail closed and require an explicit migration; no account is silently selected or removed. Regression tests cover runtime rejection of the general multi-account auth service and repeated launcher bootstrap. This enforces the single-owner account policy across the current launch paths, but does not complete remote-owner grant integration, browser session hardening, or Windows-to-OCI end-to-end authorization.\n\nThe first persistence/state-machine slice now exists in `core/owner_device_authorization.py`, with focused tests in `tests/test_owner_device_authorization.py`:

### Current browser session transport audit

The current web login endpoint returns an opaque bearer token in a JSON response. The web client stores it in tab-scoped `sessionStorage`, attaches it as an `Authorization: Bearer` header, and clears it on sign-out or a 401 response. API responses include `Cache-Control: no-store`. The current flow does not use an ambient authentication cookie, so cookie-based CSRF defenses are not the primary control for this transport. The browser token remains exposed to same-origin script execution; strict output encoding, a restrictive Content Security Policy, dependency/script integrity controls, and XSS regression testing are therefore important. Password lockout is per account and must be supplemented by edge/network rate limiting and monitoring for a public OCI deployment. This audit does not claim those deployment controls are configured.

- HTTPS-only normalized server-origin binding and same-origin verification URI validation.
- Ed25519 public-key validation and SHA-256 public-key fingerprint.
- High-entropy device code and human-enterable user code; only their SHA-256 hashes are persisted.
- Explicit owner confirmation, owner ID supplied by the trusted authenticated API layer, and approved scopes constrained to the originally requested allow-list.
- Transactional pending-to-approved/denied and approved-to-redeemed transitions using SQLite `BEGIN IMMEDIATE`.
- Proof-of-possession at redemption over a domain-separated canonical payload binding transaction ID, device-code digest, and server origin.
- One-time access-token issuance; only the token hash is stored. Owner-scoped grant inventory and explicit revocation are implemented.

**Important incomplete security boundary:** this is a store/state-machine slice, not a complete remote-owner authorization feature. No HTTP endpoints, browser approval UI, polling endpoint, API-level rate limiting/monitoring, refresh-token rotation, audit integration, production composition wiring, or Windows grant client exists yet. A store-level signed per-request proof verifier and per-grant challenge issuance limit are now implemented, but neither is connected to API middleware. The returned access token must not be accepted as a bearer credential by any route. Every privileged route must use the proof verifier before performing side effects. The store deliberately does not expose a bearer-only `authorize_token` method.

Tests have been authored but not executed in this GitHub-only session. The flow remains unavailable for production use until all rollout gates above pass.


### Signed request proof implementation slice

The store now also supports challenge-bound Ed25519 proof-of-possession for individual requests:

- A challenge is issued only for a live, non-revoked grant and an already-approved scope. Challenge issuance identifies the grant; it does not authorize the requested operation.
- Each challenge is single-use, expires after 60 seconds, and is bound server-side to the grant, configured origin, HTTP method, canonical path, SHA-256 request-body digest, scope, and issue time.
- The desktop signs a versioned canonical JSON payload with a distinct request domain separator. The server reconstructs that payload from stored challenge state and the actual request, then verifies it with the enrolled Ed25519 public key.
- Challenge consumption and verification are serialized in one SQLite write transaction. Replayed, expired, altered, wrong-key, revoked-grant, wrong-scope, and mismatched request attempts fail closed.
- Request paths are constrained to unambiguous ASCII origin-form paths; query strings, fragments, dot segments, repeated slashes, percent-encoded paths, and backslashes are rejected.

The store verifier is now connected to one deliberately narrow, read-only HTTP operation: `GET /v1/devices`. The adapter selects `devices:read` from a server-owned route-to-scope registry, rejects client-selected scopes for unsupported routes, verifies the exact empty request body and proof headers, and consumes the challenge before returning an allow-listed inventory projection. This is the first protected route only; no device pairing, revocation, inference, task, or other mutation route is enabled for owner grants. The read operation is authorized at the successful proof-verification transaction's linearization point; this does not solve revocation races for future mutations. Refresh-token rotation, Windows credential-store integration, endpoint-level challenge abuse controls, and end-to-end OCI/Windows tests remain incomplete.

- Challenge issuance is capped at 30 per grant per rolling 60-second window inside the same SQLite transaction, preventing simple challenge flooding from consuming unbounded rows.

### Authenticated owner management API slice

The ASGI runtime now optionally accepts an `OwnerDeviceAuthorizationStore` and mounts an owner-session adapter at these routes:

- `POST /v1/owner-device/authorizations/approve` — requires the authenticated single-owner session, exact JSON fields `user_code`, `scopes`, and `confirm: true`. Store validation prevents scope escalation.
- `POST /v1/owner-device/authorizations/deny` — requires the authenticated single-owner session and explicit `confirm: true`.
- `GET /v1/owner-device/grants` — returns an allow-listed inventory projection; no token, private key, challenge, or request body is returned.
- `DELETE /v1/owner-device/grants/{grant_id}` — requires a JSON body containing only `confirm: true`, and revokes only a grant owned by the authenticated owner.

The adapter rejects duplicate Authorization headers, requires exactly one application/json Content-Type for mutations, rejects duplicate JSON object keys and oversized bodies, and returns no-store responses. Approval/denial code verification is capped at 10 attempts per owner per rolling 60 seconds using a SQLite-backed counter shared across workers and restarts. It derives the owner ID only from the existing authenticated owner session. It never accepts a grant access token as a bearer credential. Public status polling is exposed separately; begin, signed redemption, challenge issuance, and signed privileged-operation routes remain unimplemented.

This remains an incomplete remote pairing flow. The ASGI runtime wiring is opt-in through the explicit `owner_device_authorization` dependency; the default web launcher does not instantiate or enable it. The credential-free status-poll route and an explicit trusted-peer resolver hook are implemented (see below), but public enrollment, signed one-time redemption, configured canonical-origin enforcement at the API boundary, network-level rate limiting, audit integration, Windows Credential Manager, desktop proof signing, proof-verification middleware, and end-to-end OCI/Windows tests remain required. Do not enable remote device administration or advertise Windows-to-OCI pairing as available until those gates are complete.

### Device authorization polling endpoint

`POST /v1/owner-device/authorizations/poll` is now available through the optional owner-device API adapter. It accepts only `{"device_code":"..."}` over JSON and does not require an owner browser session. The response is restricted to `status`, `expires_at`, and `interval_seconds`; it never returns owner identity, scopes, grant IDs, access tokens, or key material. Polling is backed by a persistent SQLite per-device-code window (30 attempts per 60 seconds); excess polling receives `slow_down` with a 10-second retry interval. Unknown codes receive a generic unavailable response.

This is only the status-poll portion of the device flow. The unauthenticated enrollment endpoint and signed one-time redemption endpoint are intentionally not exposed yet. Polling does not authorize any operation.


### Explicit trusted-proxy peer resolver hook

The poll API now accepts an optional deployment-supplied peer resolver. Without
one, it continues to use only the ASGI transport peer. With one, the resolver
receives the ASGI scope and must return a single validated client IP address.
The runtime exposes this hook as `owner_device_poll_peer_resolver`; it is
rejected unless the owner-device store is also configured.

This is an integration seam, not a built-in proxy trust implementation. A
resolver that reads forwarding headers must first validate the immediate
transport peer against an explicit trusted-proxy CIDR allow-list, reject
malformed or ambiguous forwarding chains, and select only the address added by
the trusted proxy. It must ignore forwarding headers from untrusted peers.
Resolver errors fail closed with `503 poll_source_unavailable`. Do not provide
a resolver that simply returns the first `X-Forwarded-For` value.


### Configured canonical public origin

The runtime accepts `owner_device_server_origin` as deployment configuration.
When supplied, it is validated and canonicalized as an HTTPS origin before the
owner-device adapter is mounted; request `Host`, `Forwarded`, and
`X-Forwarded-Host` values are never consulted to establish this origin. The
normalized value is exposed to the adapter as `canonical_server_origin` for
the subsequent enrollment and signed-redemption routes. Omitting it leaves
those future flows unconfigured; it does not infer an origin from an inbound
request. This configuration boundary does not yet expose enrollment or
redemption endpoints.


### Public enrollment endpoint

When a canonical origin is configured, `POST /v1/owner-device/authorizations/begin`
accepts exactly `client_name`, a base64url Ed25519 `public_key`, and requested
`scopes`. The server constructs the verification URI from the configured origin
and fixed `/device/authorize` path; it never trusts request host headers. The
response returns the one-time device and human codes, verification URI, expiry,
and polling interval. Persisted records contain only hashes of both codes.
Enrollment and signed redemption share a persistent source-IP quota (20 attempts/minute/source,
600 attempts/minute globally by default) before request parsing. Both endpoints
consume the same quota, so traffic on one reduces capacity available to the other. Deployments behind a
proxy must inject a resolver that authenticates the immediate proxy peer before
deriving the client IP. The enrollment route does not redeem credentials or
grant access; owner approval and signed redemption remain separate steps.


### Signed one-time redemption endpoint

`POST /v1/owner-device/authorizations/redeem` accepts exactly a device code
and an unpadded base64url Ed25519 signature. The enrollment response includes
the opaque transaction ID required by the domain-separated proof payload; the
client signs that payload using its private key, binding transaction, device
code digest, and configured server origin. The store verifies the signature
inside a write transaction, changes the approved request to redeemed, and
creates the grant atomically. A successful response returns the access token
once; only its SHA-256 digest is persisted. Repeated redemption and invalid
proofs return the same unavailable response. The endpoint uses the persistent
source rate limiter before parsing requests. The returned token is accepted only by the narrow signed operation documented below; it is not a general-purpose bearer credential.


### Grant-bound request challenge endpoint

`POST /v1/owner-device/grants/challenge` accepts a grant token and the exact
intended method, canonical path, target body (base64url), and required scope.
The server validates the active grant, configured origin, and scope, then
persists a short-lived single-use challenge bound to those values and the
SHA-256 digest of the target body. The challenge response contains only the
challenge ID, nonce, issue time, and expiry. Target bodies are currently
limited to 2 KiB at this endpoint to keep the challenge request bounded.
The device signs the canonical domain-separated request proof; callers can
verify it through the core store, which atomically consumes the challenge.
The target method/path/scope tuple must match the server-owned route registry. This endpoint does not grant access to arbitrary routes.


### First signed owner-grant protected operation

The optional owner-device API adapter now protects exactly `GET /v1/devices`
when a device-pairing service and configured canonical server origin are
provided. The required `devices:read` scope is selected by a server-owned
(method, path) registry; the challenge endpoint refuses any target route or
scope not present in that registry. The operation requires one each of
`Authorization: Bearer`, `X-Yuki-Challenge-ID`, `X-Yuki-Nonce`,
`X-Yuki-Issued-At`, and `X-Yuki-Signature`. Duplicate or malformed proof
headers, query strings, non-canonical timestamps/signatures, non-empty request
bodies, invalid signatures, expired/revoked grants, wrong scopes, and replayed
challenges fail closed. The owner identity for the inventory lookup comes only
from the verified grant record; the response is an allow-listed device
projection. Requests without an Authorization header or device-proof headers
are forwarded to the existing browser-session API, preserving owner web UI
behavior. A supplied bearer credential never falls back to browser-session authentication.

This route is read-only. Proof verification and challenge consumption are
serialized with grant revocation in the owner-grant SQLite transaction; a
read authorized before a later revocation may complete, which is the stated
linearization semantics. Do not reuse this pattern for mutations without
making authorization and the mutation atomic in the same transaction or
implementing a separately reviewed idempotent authorization protocol.
