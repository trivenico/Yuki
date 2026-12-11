# Authenticated Docker observation: protocol boundary

## Decision

The Docker CLI observer remains diagnostic-only. Its path ownership checks do not authenticate the process accepting a connection, and a separate socket probe cannot authenticate a later CLI connection. A trusted observer must use the same connected Unix-domain socket for both peer authentication and every Docker API request whose response it records.

The first implementation primitive is `core/sandbox_docker_peer.py`. On Linux it obtains `SO_PEERCRED` from the connected `AF_UNIX` socket, checks operator-provisioned UID/GID and executable path, captures the peer PID's boot ID and process start-time ticks, and hashes the open executable file descriptor. It returns that still-connected socket with the identity record so a caller can preserve connection binding.

## Bounded API transport

`core/sandbox_docker_api.py` adds a narrow read-only HTTP/1.1 client over that exact socket. It permits only `GET /version` and API-version-pinned `GET /containers/<full-64-hex-id>/json` requests. It never reconnects or invokes Docker CLI.

The transport requires a successful status, unique headers, JSON content type, explicit bounded Content-Length, identity content encoding, and no transfer encoding. Header bytes are capped at 16 KiB, each response body at 256 KiB (version response 32 KiB), and aggregate response bytes at 1 MiB. It rejects redirects, chunked responses, close semantics, duplicate JSON keys, and unapproved paths. Exact inspected records are reconciled using the existing strict parser and independently provisioned labels/image pins.

The result records the authenticated peer identity, API version, exact request paths and response SHA-256 digests, container identities, and aggregate response size. This is observation metadata, not yet a signed attestation. The signing schema must bind this record to the challenge nonce, manifest, lifecycle attempt/version, observation time, and peer identity before a control plane may consume it.

API version 1.41 is pinned. The daemon's advertised minimum must be no newer than 1.41, and its maximum must be at least 1.41; otherwise observation fails closed until a version change is reviewed.

## Required deployment contract

- Linux only; unsupported platforms fail closed.
- The expected UID, optional GID, executable path, and executable size bound must be provisioned by the host operator. Never learn them from Docker API output.
- The expected peer must be the actual Docker API server process. A systemd socket-activation proxy, forwarding daemon, or other intermediary is a different peer and requires a separately reviewed trust model; do not silently accept it.
- Use the returned socket for every bounded Docker API request. Do not reconnect with Docker CLI, another socket, or a second client.
- Bound request count, response headers, body bytes, parsing depth, time, and API versions. Permit only read-only endpoints needed for exact expected container IDs.
- Bind the peer identity, socket identity, challenge nonce, lifecycle attempt/version, request/response digest, observation time, and host boot identity into the signed host statement.
- Keep signing keys in a separately protected host service or hardware-backed key store. A signature proves only that the key signed the bytes; it does not prove the observer is correct or the host uncompromised.
- Challenge consumption must occur in the shared trusted control-plane ledger after signature and exact expectation verification.

## Limits

`SO_PEERCRED` authenticates kernel-reported credentials for the connected peer at connection establishment; it does not prove that the process is uncompromised, that the host kernel is trustworthy, or that a root attacker cannot replace the daemon. Executable path and digest checks are additional identity constraints, not remote attestation. The process may exit after the check while the connected socket remains open. Socket path metadata is recorded for correlation, not treated as peer authentication.

The transport does not prove daemon honesty, kernel integrity, host integrity, effective container isolation, or cleanup. It does not sign observations, extend the attestation verifier schema, advance lifecycle state, or authorize execution. Workload execution remains disabled.


## Challenge-bound signed evidence

`core/sandbox_docker_attestation.py` adds a separate verifier for a canonical Ed25519-signed observation statement. Its exact schema binds the outstanding nonce, manifest digest, runtime and workload process identity, lifecycle attempt ID and version, Docker peer PID/UID/GID/start-time/boot ID/executable path and digest/socket device+inode, pinned API version, ordered request-path/response SHA-256 pairs, and issue/expiry times.

The verifier loads the owner-scoped lifecycle snapshot through `get_verified()` rather than accepting caller-supplied lifecycle claims. It derives the expected runtime, manifest, process, boot, attempt, and version bindings from that record. The expected full container-ID set must exactly equal the lifecycle-bound runtime container ID (the current lifecycle contract represents one container per attempt); response paths must be exactly `/version` followed by its inspect path. It validates every response hash and recomputes the aggregate observation digest from the signed peer/API/response claims before consuming the challenge. A failed signature, schema, expectation, digest, or freshness check leaves the challenge unconsumed. Replay is rejected by the challenge ledger.

This verifier is intentionally separate from the general sandbox host-attestation schema. The challenge ledger still binds nonce to manifest/runtime/workload process/boot identity; lifecycle attempt/version are derived directly from the verified lifecycle store. Docker peer executable, UID/GID and socket policy remain operator-provisioned. The verifier consumes the challenge through `consume_verified_with_lifecycle()`. This operation requires the lifecycle journal and challenge ledger to use the exact same SQLite database file. It opens one `BEGIN IMMEDIATE` transaction, verifies the complete lifecycle record and hash-chained event journal, checks the expected lifecycle version and active process/container identity, requires the inspected container set to match the lifecycle-bound container, then consumes the challenge before committing. Lifecycle transitions and challenge consumption therefore serialize under the same SQLite writer lock.

This is not yet a host signing service or a complete lifecycle integration. No code here signs claims, protects private keys, independently fetches expected lifecycle values, or authorizes state transitions. A trusted host observer must construct/sign the exact schema from the actual authenticated API observation, and the control plane must verify it using separately provisioned public-key and lifecycle expectations.


## Typed host-side signing primitive

`core/sandbox_docker_signer.py` now constructs the signed schema from typed `DockerAPIObservation`, `SandboxAttestationChallenge`, and `StoredSandboxLifecycle` objects. It refuses inactive or incomplete lifecycle records, a container ID mismatch, a non-running observation, an API-version mismatch, challenge/lifecycle identity mismatch, or a peer host-boot mismatch. The lifecycle attempt ID and optimistic version are read from the lifecycle store's `get_verified()` snapshot, not accepted as caller-supplied dataclasses or free-form arguments. The signed payload is canonical JSON and includes a bounded validity interval capped by the challenge expiry.

The private key is injected as an Ed25519 key object from operator-controlled custody. This module does not load key files, persist private material, expose key bytes, provision public keys, or implement an HSM/host daemon. Production integration must call this only inside the trusted host boundary, after obtaining a verified lifecycle snapshot and a fresh challenge. The control plane enforces the signed lifecycle version in the same transaction that consumes the challenge.


## Lifecycle fencing limitation

The signer now reads the lifecycle journal itself, and the verifier independently derives its lifecycle expectations from a verified owner-scoped snapshot. Verification re-reads the journal immediately before consuming the challenge. The verifier now requires both ledgers to share one SQLite database file and performs lifecycle journal verification, version fencing, and challenge consumption in one `BEGIN IMMEDIATE` transaction. Separate database files are rejected. This closes the cross-store lifecycle/challenge race for this local SQLite deployment model; it does not provide distributed multi-host transaction semantics. Multi-host deployments must use a shared transactional database implementation with equivalent locking and durability guarantees before enabling execution.

## Typed host-observer facade

`core/sandbox_docker_host_observer.py` composes the existing peer authenticator, bounded API transport, lifecycle store, challenge ledger, and typed signer. Its operator-owned configuration fixes the socket path, expected peer UID/GID and executable path, expected labels, digest-pinned image reference and image ID, transport timeout, challenge TTL, and evidence validity. The facade derives the one permitted full container ID and all workload/lifecycle challenge bindings from a verified owner-scoped lifecycle snapshot; callers cannot supply an arbitrary container ID or claim dictionary.

The facade requires the lifecycle journal and challenge ledger to resolve to the exact same SQLite file before it can be constructed. It obtains the signing key by the lifecycle supervisor's configured key ID from an injected `DockerObserverKeyProvider`, then authenticates one Docker peer connection, performs only the bounded read-only API requests over that connection, closes it in a `finally` path, and signs the typed observation. Its result contains the challenge and opaque signed bytes, not raw Docker response bodies. It does not change lifecycle state, consume the challenge, or authorize execution; the independent verifier remains responsible for signature/policy checks and atomic challenge consumption.

This facade is a composition boundary, not an isolated host daemon. A Python protocol and injected key object do not themselves provide process isolation or protected key custody. Production deployment still requires the provider to delegate to a separately protected host service/HSM, authenticated control-plane delivery of the evidence, public-key provisioning/rotation, and an independently deployed verifier. Failures after challenge issuance can leave an unused challenge until its short TTL expires; no execution action follows such a failure.

## Non-exporting signer and independent verifier adapter

The signer now depends on the narrow `Ed25519SigningHandle.sign(bytes)` protocol rather than requiring a concrete in-process private-key object. This permits a host-service or HSM-backed implementation that accepts bounded signing requests without exporting private key material. The observer's key provider resolves only the supervisor's pre-provisioned signing-key ID. This interface is not itself protected custody: a production implementation must authenticate the observer to the key service, restrict key IDs and signing scope, rate-limit requests, audit key use, and enforce key rotation/revocation outside the workload process.

`core/sandbox_docker_verifier_service.py` adds the independent verifier-side composition. It resolves the public key from a separately provisioned registry using the lifecycle-bound key ID, pins Docker peer PID/UID/GID, process start time, host boot ID, executable path/hash, and socket device/inode in operator-owned policy, then calls the existing signature/freshness/policy verifier. That verifier atomically fences the lifecycle version and consumes the challenge in the shared SQLite transaction. The evidence cannot supply or override trusted peer policy or select an arbitrary public key.

The verifier adapter is a local service boundary, not a network transport. Authenticated evidence delivery is still not implemented. A production transport must use mutually authenticated channel identity, authorize the sender against the lifecycle owner/attempt and registered host key ID, enforce strict message-size and deadline limits, reject replayed delivery IDs, and deliver the original canonical payload/signature/challenge without rewriting signed bytes. The receiving verifier must derive the owner and attempt from authenticated transport authorization and independently load its peer policy and public-key registry. Do not treat a caller-supplied owner string, bearer token in the envelope, or TLS encryption without peer authentication as sufficient identity.

The verifier's peer process/socket expectations must be provisioned independently and remain valid for the observer's lifetime. Dynamic PID, executable, and socket inode changes require an explicit trusted policy refresh; evidence cannot update that policy. A successful signature and atomic challenge consumption establish key-origin and one-time lifecycle binding, not proof that the host kernel, Docker daemon, or observation process is uncompromised. No execution authorization or runtime mutation is exposed.

## Bounded authenticated evidence ingress

`core/sandbox_docker_evidence_transport.py` defines a canonical, bounded JSON envelope for the challenge, lifecycle version, signing-key ID, signed payload and signature. It limits the complete envelope to 96 KiB and the signed payload to 64 KiB, rejects duplicate JSON keys and non-canonical encodings, validates base64 strictly, and checks the payload digest before invoking the verifier. It transports the original signed bytes unchanged; it does not reinterpret or re-sign claims.

`AuthenticatedDockerEvidenceIngress` is the application ingress behind a mutually authenticated TLS adapter. That adapter must validate the certificate chain against the dedicated observer CA, require client-auth EKU, verify the exact SPIFFE URI SAN, check certificate validity and revocation, and derive the certificate SHA-256 fingerprint from the verified TLS peer certificate. It must not accept identity from request headers, forwarded headers, JSON, query parameters, or bearer tokens. Require TLS 1.3 where supported, disable anonymous/client-optional modes, enforce connection and request deadlines, cap request bodies before buffering, and rate-limit by certificate identity. The envelope parser's bound is a second layer, not a substitute for HTTP-server streaming limits.

The ingress maps the verified certificate fingerprint and SPIFFE ID through an operator-managed `ObserverIdentityRegistry`. That registry must return the authorized owner, one attempt ID, and its lifecycle-bound signing-key ID, and must enforce enabled/revoked state, certificate rotation, allowed host/supervisor identity, and least-privilege scope. The owner is never read from the envelope. The ingress rejects attempt or key mismatches before invoking the verifier, which independently checks lifecycle version and signature, resolves the public key from its own trust registry, and atomically consumes the challenge. Duplicate delivery therefore fails at one-time challenge consumption.

This is a transport-neutral ingress contract, not a running HTTP server, certificate authority, SPIFFE workload-identity deployment, or production registry implementation. No TLS socket is opened by this module. Until a real adapter supplies authenticated peer identity from its TLS stack and the registries are provisioned and operated securely, this path must not be exposed on a network or treated as production authentication. No execution authorization is granted.

## Dedicated mTLS server and certificate registry

The transport adapter now has two additional concrete pieces:

- `api/sandbox_docker_evidence_server.py` creates a dedicated HTTP/1.1 server for `POST /v1/sandbox/docker-observations`. It requires a client certificate signed by the configured client CA, requires a CRL and enables leaf-certificate CRL checking, checks client-auth EKU and exactly one URI SAN, derives the SHA-256 certificate fingerprint from the TLS peer certificate, rejects ambiguous/unsupported request framing, requires a bounded Content-Length JSON body, enforces a request deadline, caps concurrent connections, and returns only a minimal verification receipt. It does not expose a general API router.
- `core/sandbox_observer_identity_registry.py` stores certificate fingerprint to SPIFFE ID, owner, attempt and signing-key scope in a private SQLite database. Provisioning is idempotent only for the exact active mapping. Revocation is durable and checked on every request; a revoked fingerprint cannot be rebound. Certificate rotation uses a newly issued certificate/fingerprint and explicit provisioning, followed by revocation of the old fingerprint.

The server is constructed with `create_observer_mtls_server(config=..., ingress=...)`; construction does not start it. A supervisor must explicitly call `serve_forever()`, monitor it, and close it during shutdown. Configuration requires explicit non-wildcard bind host, server certificate/private key, client CA, and CRL paths. The TLS listener validates the chain and CRL; application code separately validates client-auth EKU and URI SAN, then checks the durable fingerprint/SPIFFE allowlist.

Operational requirements before deployment:
1. Use a dedicated observer client CA and narrowly scoped certificate issuance. Protect the server private key and registry database with host-level permissions and encrypted backups.
2. Publish and rotate signed CRLs; restart/reload the listener after CRL updates so new handshakes use the current revocation data. Registry revocation is checked per request and takes effect without restart.
3. Provision a distinct certificate mapping for each observer host and exact sandbox attempt/key scope. Never reuse one client certificate across unrelated owners or attempts.
4. Place the listener behind host/network firewall rules, expose only the configured endpoint, and monitor certificate expiry, CRL freshness, rejected identities, verification failures and saturation. The built-in connection cap is not a substitute for network-level rate limiting or DDoS protection.
5. Run it under a dedicated least-privileged service identity, supervise restarts, and test TLS/CRL behavior against the exact production OpenSSL/Python build before enabling any traffic.

This is now a concrete server and registry implementation, but it has not been executed or integration-tested in this change set. The repository does not yet provide certificate issuance, CA/CRL rotation automation, production supervisor wiring, deployment firewall policy, or a production key-registry integration. Do not expose the endpoint or treat the overall Docker observation path as production-ready until those operational controls and independent security review are complete. Verification still does not authorize execution.

## Durable idempotent evidence delivery receipts

`core/sandbox_docker_delivery_receipts.py` adds a private SQLite receipt ledger. It is required by `AuthenticatedDockerEvidenceIngress` and must use the exact same database file as the verifier's challenge ledger. The ingress now requires one `X-Yuki-Delivery-ID` request header (16–128 safe ASCII characters) and keys receipts by the authenticated client certificate fingerprint plus that delivery ID. The exact envelope SHA-256 is stored before verification.

Receipt states are deliberately conservative:

- `started`: reservation committed before signature verification.
- `accepted`: verifier succeeded and the minimal lifecycle/version/payload-digest receipt was durably committed.
- `unknown`: an exception occurred after reservation; the challenge may or may not have been consumed.

A retry with the same certificate, delivery ID and exact envelope returns the stored accepted receipt without re-running verification. Reusing the delivery ID with a different envelope is rejected. A retry while the original receipt is `started` or `unknown` is rejected for operator reconciliation; it is never automatically re-verified. The server returns the same minimal response shape for first acceptance and exact accepted retries. The signed payload bytes are unchanged and the underlying challenge remains one-time.

The receipt reservation is committed before cryptographic verification. Final acceptance is now written by `consume_verified_with_lifecycle()` in the same `BEGIN IMMEDIATE` transaction that revalidates the lifecycle journal/version and consumes the one-time challenge. The transaction updates both the challenge row and the pre-existing receipt row; if either update fails, both roll back. A crash before this transaction commits leaves the receipt unresolved and the challenge unconsumed; a crash after commit leaves both accepted/consumed. There is no longer a crash window between challenge consumption and receipt acceptance for this shared local SQLite deployment model. The ingress requires the receipt ledger and verifier challenge store to use the exact same database file. Do not manually edit or automatically expire unresolved rows. Retention, operator reconciliation tooling, and multi-host/PostgreSQL transaction semantics remain outstanding.



## Immutable delivery verification evidence

The lifecycle-fenced challenge transaction now writes a separate
`sandbox_docker_delivery_verifications` record in the same SQLite transaction
that consumes the challenge and accepts the delivery receipt. The record binds
the authenticated certificate fingerprint, delivery ID, exact envelope digest,
challenge nonce digest, lifecycle owner and attempt, expected lifecycle version,
signed payload digest, and challenge-consumption timestamp. A unique challenge
digest prevents one challenge from being associated with multiple deliveries.
Database triggers reject updates and deletes to these records.

The authenticated reconciliation API exposes this evidence through a
read-only, permission-checked lookup. A missing record is not proof that a
challenge was never consumed by older software or an external database copy;
it means this transaction-evidence schema has no matching committed record.
The evidence is durable beyond challenge-row pruning, but remains in the same
SQLite trust domain and is not independently tamper-proof against replacement
of the entire database. It does not prove the host observation was truthful or
authorize sandbox execution.

## Operator-reviewed unresolved delivery reconciliation

`core/sandbox_docker_delivery_reconciliation.py` adds a separate operator service for inspecting and reviewing `started` and `unknown` delivery receipts. It requires an injected authorization policy and checks that policy on every inspection, decision, and history read. The policy must authenticate the operator and enforce the named action; there is no permissive default and this module does not invent an authentication mechanism.

Inspection is bounded (maximum 500 rows) and returns only the certificate fingerprint, delivery ID, envelope digest, status, and timestamps. It never returns raw signed payloads or stored receipt JSON. Decisions require a current receipt snapshot, an explicit enumerated choice, and a reason. Each decision is appended to a separate hash-chained audit table; operator and reason values are stored only as SHA-256 digests. The audit chain can be checked with `verify_audit_chain()`.

The only decisions currently supported are `keep_unresolved` and `recommend_retirement`. Both are audit annotations, not receipt state transitions: neither can mark evidence accepted, consume a challenge, clear an unresolved receipt, or make a delivery ID reusable. A stale snapshot is rejected. Accepted receipts are excluded from reconciliation inventory. This is intentionally a conservative first operator surface; it does not automatically infer whether the challenge was consumed, retry verification, or mutate lifecycle state.

The service is exposed through `api/sandbox_docker_delivery_reconciliation.py`, which resolves the existing bearer session, derives the operator ID from that session, permits inspection to `agents:read`/`agents:manage`, and requires `agents:manage` for decisions. `api/runtime.py` wires the middleware when `sandbox_docker_delivery_database_path` is explicitly configured. This path MUST resolve to the exact same SQLite file used by the evidence receipt ledger and challenge store; configuring a different empty database would show an empty inventory and is an operator deployment error. No endpoint accepts raw evidence or changes receipt/challenge state. The middleware is optional and is not enabled unless the host composition supplies the database path. Audit hashes detect accidental or unauthorized modification only when the expected chain head is protected independently; they are not a tamper-proof external archive. Tests are authored but have not been executed. Do not expose this service or treat Docker evidence delivery as production-ready until authorization integration, operational retention, backup, monitoring, and independent security review are complete.
