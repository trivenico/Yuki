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

The verifier compares every claim against trusted caller expectations, validates the response digest list, recomputes an aggregate observation digest over the complete peer identity/API version/response-hash tuple, and only then atomically consumes the existing challenge. A failed signature, schema, expectation, digest, or freshness check leaves the challenge unconsumed. Replay is rejected by the challenge ledger.

This verifier is intentionally separate from the general sandbox host-attestation schema. The current challenge ledger still binds nonce to manifest/runtime/workload process/boot identity; lifecycle attempt/version and Docker peer expectations are checked against independently supplied trusted expectations at verification time. The trusted caller must obtain those values from its verified lifecycle record and operator-provisioned host policy, not from the signed payload itself.

This is not yet a host signing service or a complete lifecycle integration. No code here signs claims, protects private keys, independently fetches expected lifecycle values, or authorizes state transitions. A trusted host observer must construct/sign the exact schema from the actual authenticated API observation, and the control plane must verify it using separately provisioned public-key and lifecycle expectations.


## Typed host-side signing primitive

`core/sandbox_docker_signer.py` now constructs the signed schema from typed `DockerAPIObservation`, `SandboxAttestationChallenge`, and `StoredSandboxLifecycle` objects. It refuses inactive or incomplete lifecycle records, a container ID mismatch, a non-running observation, an API-version mismatch, challenge/lifecycle identity mismatch, or a peer host-boot mismatch. The lifecycle attempt ID and optimistic version are read from the verified stored snapshot, not accepted as free-form arguments. The signed payload is canonical JSON and includes a bounded validity interval capped by the challenge expiry.

The private key is injected as an Ed25519 key object from operator-controlled custody. This module does not load key files, persist private material, expose key bytes, provision public keys, or implement an HSM/host daemon. Production integration must call this only inside the trusted host boundary, after obtaining a transactionally verified lifecycle snapshot and a fresh challenge. The lifecycle snapshot version must be rechecked/fenced by the control plane when consuming the resulting evidence; a signature over an old version is not a license to act on a newer record.
