# Phase 160 — Authenticated device inference API

## Included

- Owner-session endpoint to mint a short-lived, single-use pairing challenge.
- Device pairing endpoint that consumes the challenge and returns the device bearer credential once.
- Owner-scoped active-device inventory and revocation.
- Owner-scoped inference job creation, listing, lookup, and cancellation.
- Device-token-only worker claim and completion endpoints, compatible with the existing `RemoteInferenceJobClient` contract:
  - `POST /v1/inference/claim`
  - `POST /v1/inference/jobs/{job_id}/complete`
- Compatibility aliases for the explicit worker route namespace:
  - `POST /v1/inference/worker/jobs/claim`
  - `POST /v1/inference/worker/jobs/{job_id}/complete`
- Runtime wiring in `scripts/run_web.py`; device pairing and inference jobs share `inference.sqlite3`.

## API trust boundaries

| Endpoint | Credential | Purpose |
| --- | --- | --- |
| `POST /v1/devices/pairing-challenges` | Browser session | Create owner-bound, expiring pairing code |
| `POST /v1/devices/pair` | Single-use pairing code | Pair legacy bearer device or enroll Ed25519 public key |
| `GET /v1/devices` | Browser session | List only the current owner's active devices |
| `DELETE /v1/devices/{device_id}` | Browser session | Revoke only the current owner's device |
| `POST /v1/inference/jobs` | Browser session | Queue work for an owned active device |
| `GET /v1/inference/jobs` | Browser session | List the current owner's jobs |
| `GET /v1/inference/jobs/{job_id}` | Browser session | Read one owned job |
| `POST /v1/inference/jobs/{job_id}/cancel` | Browser session | Cancel an owned queued/running job |
| `POST /v1/devices/{device_id}/auth-challenges` | Device ID | Issue a short-lived Ed25519 request challenge |
| `POST /v1/inference/claim` | Ed25519 signed request or legacy bearer token | Claim the next job assigned to this device |
| `POST /v1/inference/jobs/{job_id}/complete` | Ed25519 signed request or legacy bearer token + lease | Complete/fail only the device's current leased job |

Owner IDs are derived from the authenticated session. Device credentials cannot access owner routes, and browser sessions cannot claim worker jobs. Owner-facing job projections omit input text and lease tokens. Worker claim returns only the fields required by the existing remote worker client.

## Revocation and transaction model

The pairing and job services must use the same SQLite database. Job creation, worker claim, and worker completion begin an immediate transaction and check the current device credential/ownership inside that transaction. Device revocation writes to the same database. SQLite write serialization therefore establishes a clear ordering: a claim/completion committed before revocation is valid; once revocation commits, subsequent claims/completions with that credential are rejected. Lease fencing continues to reject stale worker completions after reclaim or cancellation.

## Local use

The web launcher creates `inference.sqlite3` in the configured workspace automatically. Existing authenticated web chat setup from [Phase 159](PHASE159_AUTHENTICATED_WEB_CHAT.md) is unchanged.

Pair a worker by creating a challenge from the authenticated owner session, then submit the code and a device name from the worker. Store the returned device token in the worker's local secret store; it is never shown again by the API.

## Remaining production work

This phase exposes the authenticated job transport; it does not by itself provide a hardened public deployment or complete remote-worker operations. Before internet-facing production, add deployment-specific request rate limits, trusted-host/origin controls, structured security telemetry, backup/restore verification, and operational monitoring. The worker process still needs supervised lifecycle management, bounded concurrency, health reporting, and end-to-end tests against a real local/remote model runtime. HTTPS is mandatory for non-loopback access.

## Ed25519 worker authentication

Pairing accepts an optional base64-encoded 32-byte Ed25519 public key in the owner-created pairing redemption request. When present, the service stores the public key and returns an empty `device_token`; key-enrolled devices cannot authenticate through the legacy bearer-token route.

A key-enrolled worker obtains a fresh challenge with `POST /v1/devices/{device_id}/auth-challenges`. The response includes `challenge_id` and a base64-encoded `message`. For each worker operation, the client canonicalizes the JSON request body with sorted keys and compact separators, computes its SHA-256 digest, and constructs the context bytes as `UPPERCASE_METHOD + LF + PATH + LF + lowercase_hex_sha256`. It signs `message_bytes + NUL + HTTP + NUL + context_bytes` with its Ed25519 private key and sends the signature as base64 in `X-Yuki-Device-Signature`, alongside `X-Yuki-Device-ID` and `X-Yuki-Challenge-ID`.

The server verifies the signature, consumes the challenge once, then rechecks that the signed device remains active inside the same SQLite transaction that claims or completes the inference job. The method, path, and canonical body digest are signed, preventing proof reuse for a different worker action or altered payload. Each HTTP operation requires a new challenge. Challenges expire, and outstanding challenge rows are bounded per device. Challenge issuance is serialized in SQLite and limited to 20 requests per device per rolling 60-second window; excess requests receive HTTP 429 (`device_challenge_rate_limited`). This is an application-level per-device control, not a substitute for edge/IP rate limiting on an internet-facing deployment.

Legacy devices without a public key continue using the documented bearer-token flow until owner-approved re-enrollment. This API integration provides Ed25519 proof of possession, not hardware attestation. The client must still keep private keys in protected OS/hardware storage and use HTTPS outside loopback.


The reusable `RemoteInferenceJobClient` supports both compatibility bearer mode and signed mode. Signed mode is configured with `device_id` and a trusted `signer(bytes) -> bytes` callback, with no bearer token. It fetches a new challenge for each claim/completion request and signs the bound context. The callback is the client-side security boundary: production desktop/worker composition must source it from a non-exportable or OS-protected Ed25519 private key, never a plaintext config value. `LocalInferenceWorker` accepts this signed transport with `device_token=None`; its model allow-list and bounded Ollama execution policy remain unchanged.

## Windows device private-key storage

The desktop extra already includes `cryptography` and `keyring`. `core.device_signing_key_store.WindowsDeviceSigningKeyStore` explicitly selects the Windows Credential Manager backend (`WinVaultKeyring`) and fails closed when it is unavailable; it does not use keyring's automatic backend selection or a file/plaintext fallback.

The owner device-enrollment flow should:
1. Construct the store on Windows and call `create_pending_key()`. This generates Ed25519 locally and persists the private key in Credential Manager before any network enrollment. The returned raw 32-byte public key is the only key material sent to Yuki. A non-secret pending handle is also persisted, and a second pending enrollment is rejected until the first is resolved.
2. If the app restarts, call `recover_pending_key()` to recover the pending handle and public key without exporting private material. If the owner abandons enrollment, `discard_pending_key()` explicitly removes the pending credential.
3. Obtain an owner-authenticated pairing code from `POST /v1/devices/pairing-challenges` and redeem it at `POST /v1/devices/pair` with the public key.
4. After receiving the server-issued `device_id`, call `bind_device(pending_id, device_id)`. The store writes and reads back the device-scoped credential and a non-secret binding receipt before deleting the pending entry. Retries are idempotent only for that exact pending-handle/device-ID pair.
5. Construct the worker transport with `RemoteInferenceJobClient.from_device_key_store(base_url, device_id, key_store)`. The client receives only a signing callback; private-key bytes are loaded from Credential Manager only when a request needs signing.
6. After owner-authenticated server-side revocation succeeds, call `delete_device_key(device_id)` to remove the local private key. Do not delete local key material before the server has accepted revocation.

The key-store tests use an injected in-memory credential backend and do not claim to validate Windows Credential Manager behavior. A Windows CI/runtime validation and an end-to-end enrollment test remain required. Device-key rotation is not yet exposed as an in-place API operation; until that lifecycle is implemented, rotate by owner-authorized revocation and fresh enrollment on the replacement device.


## Desktop-to-OCI owner-session boundary

The native desktop currently authenticates against its local profile database (`auth.sqlite3`) through `DesktopSessionManager`. The remote inference API resolves owner sessions against the server's own `BuiltInAuthService` database. These are separate trust domains: a local desktop session token is not an OCI owner credential and must never be forwarded to the remote API as though it were one.

Consequently, the Windows key-store and signed worker transport can be composed locally, but automatic desktop-to-OCI enrollment is not complete. The desktop needs a separately established remote-owner session before it can call owner-only pairing, inventory, or revocation endpoints. That remote session must be acquired through an explicit secure authorization flow, stored separately in the OS credential manager, scoped to the configured Yuki server, and independently revocable. Do not solve this by copying local session rows, sharing SQLite databases across machines, accepting an owner ID from the desktop, or reusing a local token.

The current API does not yet expose a dedicated desktop remote-owner authorization/device-code flow. Until that is implemented and reviewed, enrollment against a remote OCI server must use an already authenticated owner session from that server's supported owner interface. Local desktop sign-in alone does not authorize remote device administration.


Owner-created pairing codes are also rate-limited: at most 10 are issued per
owner in a rolling 60-second window. Issuance is serialized with SQLite
`BEGIN IMMEDIATE`, and excess requests receive HTTP 429
(`pairing_challenge_rate_limited`). This prevents an authenticated desktop
session from generating an unbounded stream of enrollment credentials. The
limit is independent of the per-device signed-auth challenge limit.
