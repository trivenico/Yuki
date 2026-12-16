# Local inference artifact attestation

Status: cryptographic verifier and durable one-time challenge primitives are
implemented; trusted supervisor, loader measurement and runtime enforcement
remain deployment blockers.

## Why this boundary exists

Yuki's current local inference integrations are clients of separately managed
loopback services. The llama.cpp adapter sends Chat Completions requests to a
loopback HTTP endpoint. The Unsloth-compatible adapter uses the shared
OpenAI-compatible client against a loopback endpoint. Ollama uses its local
HTTP API. These adapters do not open or load model weight files inside Yuki's
Python process.

Consequently, FileArtifactVerifier can verify a file in Yuki's trusted
artifact directory, but it cannot prove that a separately managed inference
server loaded that file. Comparing a configured model name or a server's
ordinary model-list response is not a cryptographic attestation of loaded weights.

## Required deployment protocol

1. **Immutable artifact identity.** Bind a never-reused candidate ID to
   provider ID, model ID, and artifact digest. Yuki now provides
   `providers.model_manifest` for a canonical versioned manifest with sorted
   normalized relative paths, per-file lengths and SHA-256 digests, no
   symlinks or duplicate/case-colliding paths, and bounded file count and
   total bytes. `providers.model_artifact_verifier` can stream-verify every
   listed file beneath a trusted root on supported POSIX systems using
   directory-descriptor-relative no-follow opens. The portable fallback is
   more limited; immutable artifact storage remains recommended.
2. **Trusted server identity.** Launch the inference server under a trusted
   deployment supervisor. An unauthenticated loopback response is not
   sufficient: other local processes can connect to loopback.
3. **Loaded-object binding.** The server or a loader-integrated sidecar must
   report the digest of the exact immutable artifact objects it loaded, not
   a configured path, tag, repository name, or separate metadata file.
4. **Authenticated attestation.** Sign a versioned attestation containing
   server identity, candidate ID, provider/model ID, artifact or manifest
   digest, loader/runtime version, and a fresh Yuki-supplied nonce. Verify
   against a deployment-pinned public key and reject stale/replayed nonces.
5. **Lifecycle binding.** Invalidate attestation after server restart, model
   unload/reload, artifact change, or candidate revocation. Prevent replacement
   between attestation and inference; immutable content-addressed storage is
   preferred.
6. **Fail-closed evaluation.** Require successful attestation for the active
   candidate before constructing or dispatching inference. Missing, invalid,
   expired, mismatched, or unavailable attestation fails evaluation. No
   automatic model fallback.
7. **Audit and recovery.** Persist bounded identifiers and digest evidence;
   define restart, revocation, key rotation, incident response, and rollback.

## Explicit non-goals

- Do not treat model names, tags, endpoint /models output, Ollama display
  metadata, or a path checked before an independent load as proof of weights.
- Do not expose an unauthenticated public attestation endpoint.
- Do not let model output, benchmark scores, or attestation grant tools,
  permissions, autonomy, or deployment authority.
- Do not silently download weights, execute remote model code, or change the
  active production model during evaluation.

## Verification foundation

Yuki now provides `providers.inference_attestation.verify_inference_attestation`.
It verifies an Ed25519-signed, exact-schema response against deployment-pinned
public keys and caller-supplied expected values for the fresh nonce, server
identity, process generation, candidate/provider/model, manifest digest and
loaded artifact digest. It enforces a short validity window and rejects
unknown keys, altered payloads, mismatches, expired/future attestations and
unsupported fields. The verifier is intentionally stateless: the caller must
issue cryptographically unpredictable single-use nonces, persist and consume
them exactly once, and independently bind `process_generation` to the live
supervisor process. It does not launch or supervise a server, issue challenges, persist nonce
state, or prove that a compromised supervisor is honest.

## Current implementation boundary

Yuki provides:
- owner-scoped immutable evaluation candidate metadata and a registry-bound
  adapter resolver;
- canonical multi-file model manifest validation, pinned-key Ed25519 manifest
  signature verification, and bounded artifact-file verification;
- Ed25519 inference-attestation verification against expected process,
  candidate, manifest, loaded-artifact and nonce identities;
- `InferenceChallengeStore`, which issues random short-lived nonces, stores
  only nonce hashes in a private SQLite database, binds each challenge to the
  exact server/process/candidate identity, and atomically consumes it once;
- `verify_and_consume_inference_attestation`, which verifies the signed
  response before consuming the persisted challenge. Failed signatures and
  identity mismatches do not consume a valid challenge.
- Atomic pending-challenge invalidation by exact process generation, server,
  or candidate through `invalidate_process`, `invalidate_server`, and
  `invalidate_candidate`. The trusted supervisor/revocation coordinator must
  invoke these methods; the store does not observe lifecycle changes itself.

The challenge store uses Yuki's existing private SQLite path preparation,
WAL mode, full synchronous commits, a bounded pending-challenge count and
SQLite write transactions. Concurrent consumers are serialized by
`BEGIN IMMEDIATE`; only one can consume a nonce. POSIX storage permissions
are owner-only. Windows ACL hardening remains a deployment responsibility.

These are cryptographic and persistence primitives, not a complete inference
attestation system. Yuki still lacks publisher/supervisor key provisioning,
rotation/revocation, a trusted inference-server supervisor, server-side
measurement of the exact loaded objects, independent process-generation
observation, restart/unload/reload invalidation, and adapter binding that
prevents a model swap between attestation and inference. The artifact verifier
report continues to set `loaded_model_attested=false`.

Local inference evaluation must remain disabled where deployments cannot
independently establish loaded-artifact identity and bind the measured object
to the actual inference request. New challenge lifecycle tests are committed
but require exact-head CI and review; local execution is not available in this
GitHub-only session.
