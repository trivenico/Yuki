# Gate-first execution protocol v1 — design contract

**Status:** design proposal; not implemented or security-approved  
**Scope:** host supervisor ↔ gate process control channel for PR #1346  
**Execution status:** disabled until the gate binary, host session, OCI create contract, and Linux acceptance suite ship together.

This document narrows the missing protocol into an implementable contract. It is not evidence that any control is currently enforced.

## Security boundary and assumptions

The host supervisor is the policy decision point. The gate is an untrusted, short-lived protocol peer until the host binds it to a specific container and process identity. The workload is fully untrusted.

Trusted inputs must come from host-owned sources:
- immutable task lease and owner identity from the task service;
- canonical execution-spec bytes and digest from the persisted spec;
- validated sandbox policy and policy digest;
- image digest from the immutable image reference;
- workspace snapshot identity from a host-side workspace resolver;
- container ID and labels from the Docker lifecycle client, cross-checked against host runtime metadata;
- process identity and exec event from a host observer independent of gate messages.

Never accept a gate-supplied field as proof of its own container, UID, PID, image, namespace, cgroup, command, or policy identity.

The host supervisor and its observer are trusted computing-base components. Docker API responses alone are not runtime attestation. The design assumes a Linux host with a trusted kernel and a host-side observer able to establish process identity and observe exec events. If that observer is unavailable or cannot correlate the event to the container, execution is denied.

## Transport and framing

- Use one AF_UNIX stream socket inside the per-run host-created private directory (directory mode 0700; socket mode 0600).
- The host creates, binds, listens, and owns the socket before container start. The gate receives only the socket path, not directory write access beyond what is strictly required to connect.
- On accept, the host obtains peer credentials with Linux SO_PEERCRED. It checks the peer UID against the configured expected host UID using an independently configured UID-map resolver; it records PID, UID, GID, and PID start time.
- The host cross-checks the peer PID against the exact container's host PID, cgroup membership, PID namespace mapping, and container ID using host-owned runtime/procfs sources. A matching UID alone is insufficient.
- One connection only. Reject a second connection, reconnect, or concurrent peer.
- Each frame is a 4-byte unsigned big-endian length followed by UTF-8 JSON. Maximum frame: 16 KiB. Maximum nesting depth: 8. Reject duplicate JSON keys, unknown protocol versions, unknown message types, invalid UTF-8, non-object roots, extra fields, truncated frames, zero-length frames, oversized frames, and trailing bytes.
- Every read/write is nonblocking or deadline-bounded. The total handshake deadline is the configured listener timeout; every individual frame has a shorter fixed I/O deadline. No unbounded buffering.
- Socket close, EOF, malformed input, timeout, or peer credential mismatch is terminal denial. There is no retry on the same run.

## Canonical envelope

Every message has exactly these fields:
- `version`: integer `1`;
- `type`: one of the state-specific message names below;
- `run_nonce`: 32 random bytes encoded as 64 lowercase hexadecimal characters;
- `sequence`: monotonically increasing integer starting at 0;
- `body`: message-specific object with an exact schema.

The host creates the nonce with an OS cryptographic random source before container creation and passes it to the gate as a private argument/file descriptor. The nonce is bound to this run and is never reused. The host validates the expected sequence and message type at every transition. Duplicate, skipped, reordered, or replayed messages terminate the session.

Canonical authorization bytes are UTF-8 JSON with sorted keys, compact separators, no NaN/Infinity, no duplicate keys, and exact schema validation. Hash with SHA-256. Do not rely on JSON object insertion order or Python repr.

## State machine

Only these transitions are permitted:

1. `CREATED → LISTENING`: host creates private directory and socket, generates nonce, sets deadlines.
2. `LISTENING → PEER_AUTHENTICATED`: exactly one gate peer connects; SO_PEERCRED and UID mapping pass.
3. `PEER_AUTHENTICATED → IDENTITY_BOUND`: host independently correlates PID/start-time/UID/GID, PID namespace, cgroup, and exact container ID. The collector invokes `bind_gate_identity` only with this verified identity record.
4. `IDENTITY_BOUND → CHALLENGED`: host sends challenge containing nonce, protocol version, and a digest of the host-observed container/process identity.
5. `CHALLENGED → READY`: gate responds with nonce, challenge digest, and its compiled protocol/build identifier. This is a protocol liveness response, not attestation of the binary's provenance.
6. `READY → AUTHORIZED`: only the trusted collector may invoke the one-shot release callback after it validates the persisted task lease, owner, worker, immutable execution spec, policy, image, workspace snapshot, and approved command. Host constructs the canonical authorization object; the gate cannot choose or amend it.
7. `AUTHORIZED → EXEC_OBSERVED`: host observer reports execve/execveat for the same PID identity (PID plus start time and container/cgroup identity) and exact argv/env policy. The collector returns only after this independent observation succeeds.
8. `EXEC_OBSERVED → CLOSED`: host closes the control socket and session; post-exec monitor owns bounded runtime/output/cancellation monitoring.

Any unlisted transition is invalid. There is no transition from failure back to a live state. The host's release callback is one-shot and idempotent only for the exact same completed release result; a second distinct release is denied. Session close before EXEC_OBSERVED denies execution and requires container cleanup/reconciliation.

## Authorization object

The host-generated authorization object binds all of the following:
- protocol version and per-run nonce;
- task ID, owner ID, worker ID, and current lease generation/token digest;
- execution-spec ID and SHA-256 digest of canonical persisted spec bytes;
- immutable image reference and image digest;
- sandbox policy digest and all enforced resource limits;
- exact argv as an ordered array of strings;
- explicit environment allowlist and exact permitted environment values;
- workspace identity, read/write mount policy, and snapshot digest;
- container ID, container name, host PID, PID start time, UID/GID, PID namespace identity, and cgroup identity;
- authorization expiry and one-shot release identifier.

The authorization payload is generated from trusted host state. It is not accepted from the gate or worker. Do not put bearer tokens, provider credentials, host secrets, or unrestricted environment variables in this payload or container.

The gate must verify the payload's integrity and freshness before exec. For v1, use an authenticated local control channel plus a host-held per-run secret delivered through a protected inherited file descriptor; derive a per-run MAC key using HKDF-SHA-256 with the nonce as salt and a protocol-specific context. Use HMAC-SHA-256 over canonical authorization bytes. The secret must never be exposed in argv, environment, logs, labels, or workspace mounts. Compare MACs in constant time. If protected FD passing and peer isolation cannot be guaranteed by the container create configuration, do not enable this protocol.

## Exact exec observation

The observer must verify:
- exec event is for the exact bound PID and PID start time, not merely a recycled PID;
- event remains in the bound container cgroup and namespace identity;
- executable path and argv exactly match the host authorization object;
- environment contains only the allowed keys and expected values;
- no second exec event or replacement process is accepted as the authorized workload;
- the observation occurs before the configured deadline.

The observer must distinguish gate bootstrap from workload exec. The gate PID is expected to exec-replace itself once; that transition must preserve PID and start time. A forked child, helper process, shell intermediary, changed argv, unexpected environment, or PID change is denial unless the protocol is explicitly revised and independently reviewed.

## Cancellation, timeout, and cleanup

- Cancellation before authorization: close socket, deny release, remove the exact created container ID, and verify removal.
- Cancellation after authorization but before observed exec: revoke the release state, close the session, remove the container, and report failure/cancellation. If revocation cannot be confirmed, quarantine for operator reconciliation.
- Observer timeout, lease loss, malformed frame, disconnect, or failed MAC: deny/terminate; no direct Docker exec fallback.
- After exec observation: the existing bounded post-exec monitor handles deadline, output cap, cancellation, and lease loss.
- Cleanup is not successful merely because `docker rm` returned zero. The lifecycle client removes by the full immutable container ID and then requires a successful daemon-side `docker ps -a` query filtered by that exact ID with empty output. A daemon error, malformed output, or any matching container requires operator reconciliation. Confirmed removals are cached by full ID only to make duplicate monitor/executor cleanup idempotent.
- Delete the private directory only after the socket is closed and all session resources are released. If cleanup fails, surface a hard failure and preserve enough non-secret identifiers for reconciliation.

## Required executable/build controls

The gate executable is a separately versioned artifact:
- source lives in the repository and is reviewed with the host session;
- build is reproducible or provenance-attested;
- release is pinned by immutable image digest and binary SHA-256;
- image is built from a minimal, pinned base and contains no shell or package manager unless explicitly justified;
- gate source and host protocol share golden test vectors for canonical encoding, MAC, and state transitions;
- container create arguments mount only the required socket and workspace, use read-only root filesystem, drop all capabilities, no-new-privileges, restrictive seccomp and AppArmor, bounded resources, and network disabled by default;
- gate gets no Docker socket, host PID namespace, host network, privileged mode, or host secret mounts.

## Mandatory tests before enabling

Unit and property tests:
- valid complete handshake and one release;
- wrong UID/GID, PID, PID start time, cgroup, namespace, or container ID;
- nonce mismatch, replay, duplicate/reordered sequence, duplicate release;
- wrong task/owner/worker/lease generation/spec/image/policy/argv/env/workspace digest;
- invalid MAC, non-constant-time comparison regression guard, expired release;
- duplicate JSON keys, invalid UTF-8, unknown keys/types, deep nesting, truncated/oversized frame, trailing bytes;
- timeout and cancellation at every state transition;
- PID reuse and same-PID/different-start-time cases;
- exec event with shell intermediary, fork, changed argv/env, second exec, or wrong cgroup;
- disconnect, socket replacement/symlink, socket permission race, and cleanup uncertainty;
- gate crash before/after release and after exec observation.

Linux integration tests must use a disposable host and real kernel/runtime controls. Test user namespaces, UID maps, cgroups, mount propagation, read-only root, dropped capabilities, no-new-privileges, seccomp, AppArmor, network isolation, procfs visibility, PID correlation, and cleanup after daemon errors. Mock-only tests cannot establish those properties.

## Implementation sequencing

1. Add golden vectors and pure canonical-envelope/MAC validation helpers.
2. Implement the gate executable and host session together with the same state machine.
3. Implement Docker create argv with no workload command and no secret-bearing env/labels.
4. Add a trusted host observer adapter and explicit identity record type.
5. Add adversarial unit tests and disposable Linux integration tests.
6. Run CI on Linux/macOS/Windows for import and portability; gate runtime acceptance remains Linux-only.
7. Keep the executor unavailable by default until host acceptance and independent security review pass.

**Non-goal:** making the existing fake-session executor unit test pass is not a security milestone. The goal is a real gate binary, real authenticated protocol, and independently observed exact exec.

## Current observer implementation boundary

The host-side identity observer composes the repository's pidfd-backed process
snapshot, namespace read-back, and descriptor-pinned cgroup v2 membership
verification. Its result is a point-in-time identity record, not an attestation
and not a race-free binding to a later exec event. The caller must obtain the
container ID, host PID, expected UID/GID, cgroup-relative path, and trusted
cgroup mount-root descriptor from one authenticated runtime lifecycle record.
The observer does not independently prove that a supplied container ID owns a
supplied PID or cgroup path. That correlation remains a required lifecycle
adapter responsibility and must be tested against the actual container runtime.

The observer rechecks PID start time, pidfd liveness, namespace inode, and
cgroup membership around its reads. This reduces ordinary PID-reuse and
membership-change windows but does not close a malicious process race. The gate
must remain blocked until the supervisor has completed binding, and the
independent exec observer must correlate the later exec event to this exact
identity tuple. Mocked unit tests are not Linux runtime acceptance tests.

## Docker runtime PID correlation slice

The Docker lifecycle client now has a narrow inspect operation that accepts the exact CreatedGateContainer record and checks the daemon response against its full container ID, generated name, running state, positive host PID, immutable image reference, and expected task/worker labels. The response is bounded, strictly decoded, and duplicate JSON object keys are rejected. Its result is a validated GateContainerRuntimeIdentity value object.

observe_gate_container_process_identity now accepts the configured Docker lifecycle client and exact CreatedGateContainer record, performs inspect internally, and forwards the returned PID/container ID into the host procfs/cgroup observer. It deliberately does not accept a caller-constructed GateContainerRuntimeIdentity as proof of provenance; ordinary Python dataclasses are forgeable values. The observer still requires a trusted cgroup mount-root descriptor and expected relative cgroup path.

This closes only the daemon-record-to-PID input substitution gap. Docker inspect is still a daemon assertion, not kernel proof. The cgroup path/root descriptor must be provisioned by a trusted host supervisor, and independent kernel observation plus later exec-event correlation remain mandatory. No gate authorization is released by this slice.
