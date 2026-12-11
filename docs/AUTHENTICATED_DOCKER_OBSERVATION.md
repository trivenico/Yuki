# Authenticated Docker peer observation: protocol boundary

## Decision

The Docker CLI observer remains diagnostic-only. Its path ownership checks do not authenticate the process accepting a connection, and a separate socket probe cannot authenticate a later CLI connection. A trusted observer must use the same connected Unix-domain socket for both peer authentication and every Docker API request whose response it records.

The first implementation primitive is `core/sandbox_docker_peer.py`. On Linux it obtains `SO_PEERCRED` from the connected `AF_UNIX` socket, checks operator-provisioned UID/GID and executable path, captures the peer PID's boot ID and process start-time ticks, and hashes the open executable file descriptor. It returns that still-connected socket with the identity record so a caller can preserve connection binding.

## Required deployment contract

- Linux only; unsupported platforms fail closed.
- The expected UID, optional GID, executable path, and executable size bound must be provisioned by the host operator. Never learn them from Docker API output.
- The expected peer must be the actual Docker API server process. A systemd socket-activation proxy, forwarding daemon, or other intermediary is a different peer and requires a separately reviewed trust model; do not silently accept it.
- Use the returned socket for bounded HTTP requests and responses. Do not reconnect with Docker CLI, another socket, or a second client.
- Bound request count, response headers, body bytes, parsing depth, time, and API versions. Permit only read-only endpoints needed for the exact expected container IDs.
- Bind the peer identity, socket identity, challenge nonce, lifecycle attempt/version, request/response digest, observation time, and host boot identity into the signed host statement.
- Keep signing keys in a separately protected host service or hardware-backed key store. A signature proves only that the key signed the bytes; it does not prove the observer is correct or the host uncompromised.
- Challenge consumption must occur in the shared trusted control-plane ledger after signature and exact expectation verification.

## Limits

`SO_PEERCRED` authenticates kernel-reported credentials for the connected peer at connection establishment; it does not prove that the process is uncompromised, that the host kernel is trustworthy, or that a root attacker cannot replace the daemon. Executable path and digest checks are additional identity constraints, not remote attestation. The process may exit after the check while the connected socket remains open. Socket path metadata is recorded for correlation, not treated as peer authentication.

The primitive does not yet issue Docker HTTP requests, parse API responses, sign observations, extend the attestation schema, or advance lifecycle state. It grants no execution or cleanup authorization. Workload execution remains disabled.
