# Durable inference attestation challenges

Status: implemented as a local persistence primitive; not yet composed with a
trusted inference-server supervisor or a production evaluation gate.

## Challenge lifecycle

`providers.inference_challenge_store.InferenceChallengeStore` issues
cryptographically unpredictable, short-lived nonces and binds each challenge
to the expected server ID, process generation, candidate/provider/model,
manifest digest and loaded-artifact digest. The database stores only a
SHA-256 hash of each nonce, not the bearer token itself.

Consumption uses a SQLite `BEGIN IMMEDIATE` transaction and a conditional
single-use update. Concurrent consumers across store instances/processes are
serialized by SQLite; exactly one can consume a challenge. Identity mismatch
does not consume the challenge. Expired and consumed records are pruned when
new challenges are issued, and the number of pending challenges is bounded.

The database uses Yuki's existing `prepare_private_sqlite_path` helper,
including owner-only POSIX file and parent-directory permissions and
single-link/symlink checks. This is defense in depth, not encryption; Windows
ACL hardening remains a deployment responsibility.

## Explicit invalidation

The store exposes atomic pending-challenge invalidation operations:

- `invalidate_process(server_id, process_generation)` removes challenges for
  one exact process generation.
- `invalidate_server(server_id)` removes all pending challenges for a server
  during shutdown, restart or replacement.
- `invalidate_candidate(candidate_id)` removes pending challenges after a
  candidate is revoked or replaced.

These operations use an immediate SQLite transaction and return the number of
pending challenges removed. They are idempotent; consumed challenges are not
changed. The trusted supervisor or candidate-revocation coordinator must call
the appropriate operation as part of its lifecycle transition. The store does
not observe process exits or candidate state by itself.

## Required composition

A future trusted supervisor integration must:

1. Generate and persist a fresh process-generation identifier at each server
   start and independently bind it to the live process.
2. Issue a challenge for the exact active candidate and loaded artifact.
3. Obtain the signed response from a loader-integrated attestation endpoint.
4. Verify its signature with `verify_inference_attestation` and compare every
   field with the issued challenge.
5. Atomically consume the nonce only after the signature and all identity
   checks succeed. A failed signature or mismatched response must not consume
   a valid challenge.
6. Invalidate outstanding challenges and cached attestation on restart,
   unload/reload, artifact replacement or candidate revocation.
7. Bind the subsequent evaluation adapter to the same immutable loaded
   object/process generation; prevent a swap between attestation and inference.

The store does not start, stop, supervise or authenticate a server. It does not
prove that a server is honest, that a loader measured the actual loaded bytes,
or that the later inference request used the measured object. The signed
attestation verifier remains a separate cryptographic check; this store adds
durable one-time challenge consumption, not end-to-end loaded-weight proof.

## Tests and release boundary

Regression tests cover nonce secrecy at rest, owner-independent process
identity binding, mismatch behavior, expiry boundaries, capacity bounds,
restart durability and concurrent single-use consumption. They are committed
but must pass exact-head CI before this component is accepted. Local test
execution is not available in the current GitHub-only editing session.

Do not enable model evaluation against separately managed inference servers
until supervisor, loader measurement, process lifecycle invalidation,
attestation-to-inference binding and platform-specific storage/security review
are implemented and independently accepted.
