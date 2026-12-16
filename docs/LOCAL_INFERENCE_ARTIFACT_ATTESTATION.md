# Local inference artifact attestation

Status: deployment contract; no local inference server attestation protocol is
implemented by Yuki yet.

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
supervisor process. It does not launch or supervise a server, issue challenges,
prevent replay on its own, or prove that a compromised supervisor is honest.

## Current implementation boundary

Yuki currently provides owner-scoped immutable candidate metadata,
RegisteredCandidateAdapterResolver, canonical multi-file manifest validation,
pinned-key Ed25519 manifest signature verification, and bounded streaming
verification of listed artifact files beneath a trusted local root. POSIX
verification uses directory-descriptor-relative no-follow opens; non-POSIX
fallback has weaker race resistance. The artifact verifier report explicitly
sets `loaded_model_attested=false`.

Yuki does not yet implement publisher/supervisor key provisioning,
rotation/revocation, a trusted inference-server supervisor, server-side
loaded-object measurement, single-use nonce issuance/consumption, lifecycle
invalidation, or runtime composition that enforces those checks. The new
attestation verifier validates a supervisor-signed claim; no trusted supervisor
or production loaded-object attestation source is included yet. Local inference evaluation must remain disabled in
deployments that cannot independently establish loaded-artifact identity.
