# Evaluation API boundaries

Status: authenticated evaluation execution and a durable candidate registry are
implemented as composable foundations. They are not a complete production
candidate-governance, semantic-evaluation, or model-promotion system.

## Current execution path

- `AuthenticatedEvaluationAPI` exposes `POST /v1/evaluations/runs`,
  `GET /v1/evaluations/runs`, and owner-scoped run retrieval.
- The API resolves the bearer session and derives the owner from the
  authenticated principal. Request bodies cannot supply an owner, provider,
  model identity, or evaluation report.
- A caller selects a benchmark revision by ID, version, and expected SHA-256
  digest, plus a candidate identifier. The client cannot submit a callable or
  provider configuration.
- `EvaluationCandidateRegistry` persists owner-scoped candidate IDs,
  provider/model identifiers, artifact SHA-256 digests, registration times,
  and active/revoked state in private SQLite. Candidate identity fields are
  immutable; a changed artifact requires a new candidate ID.
- `RegisteredCandidateAdapterResolver` resolves an active candidate for the
  authenticated owner, requires an `artifact_verifier` callback to return
  literal `True`, constructs the trusted adapter, and checks that its
  provider/model identity matches the registry record. Pass this resolver as
  `EvaluationService.adapter_for_candidate`.
- `FileArtifactVerifier` remains the bounded single-file verifier for the
  existing evaluation-candidate path. Separately, `providers.model_manifest`
  validates canonical multi-file model bundle metadata and
  `providers.model_artifact_verifier.verify_model_bundle` streams SHA-256 over
  every listed file beneath a trusted root. On supported POSIX systems it
  walks from an opened root using directory descriptors and no-follow opens;
  it rejects symlinks, hard links, non-regular files, size mismatches and
  digest mismatches. Deployment code must supply and protect the trusted
  artifact root and candidate-to-manifest mapping. The portable fallback does
  not claim equivalent race resistance.
- The verifier does not itself load model files or guarantee that a provider
  later loads the same bytes. Current Ollama, llama.cpp, and Unsloth-compatible
  adapters are clients of separately managed loopback inference servers; they
  do not load weights in Yuki's Python process. A local file hash therefore
  does not attest which weights those servers loaded. Deployment must bind
  verification to the exact immutable object consumed by the loader, or use a
  trusted loader-integrated attestation protocol. See
  `docs/LOCAL_INFERENCE_ARTIFACT_ATTESTATION.md` for the required trust,
  nonce, signature, lifecycle, and fail-closed contract. Until that is
  implemented and composed, local inference candidate evaluation must remain
  disabled where loaded-artifact identity cannot be established. Yuki now has
  a stateless Ed25519 challenge-response verifier in
  `providers.inference_attestation.verify_inference_attestation`; it checks
  signed claims against expected nonce, server/process generation, candidate,
  model and artifact identities plus a short validity window. It does not
  issue or consume nonces, supervise the server, measure loaded objects, or
  invalidate attestations after lifecycle events. Those responsibilities
  remain deployment controls and must be implemented before evaluation is enabled. Adapter
  construction must additionally enforce provider authorization, availability,
  classification policy, and transport-level deadlines.
- Candidate registration is currently a trusted server/operator action; no
  public candidate-management API is exposed. Revocation prevents future
  resolver lookups but does not terminate evaluations already in progress.
- Evaluation run records persist candidate IDs and provider/model identity.
  Deployments must retain the append-only candidate registry as the authoritative
  mapping from those IDs to artifact digests. Never reuse an ID for a new model
  artifact.
- The run store enforces owner-scoped idempotency, bounded claims, immutable
  reports, and durable retrieval. Runtime composition remains optional:
  `build_conversation_runtime` wraps the app with the evaluation API only when
  an `EvaluationService` is supplied.

## What this does not establish

- The built-in evaluator currently scores required/forbidden term assertions,
  response bounds, runtime errors, and latency. These are smoke checks, not
  semantic reasoning, factuality, calibration, generalization, safety,
  creativity, or ASI evidence.
- An evaluation report is evidence about observed outputs in one bounded run.
  It is not evidence that model weights, code, or tool permissions are safe.
- The evaluator's `approval_required=True` flag keeps a run ineligible for
  promotion; it is not an operator-approval workflow or a model-promotion API.
- No evaluation score may automatically promote a candidate, change routing,
  enable tools, expand autonomy, or modify production weights.
- The registry's record digest detects inconsistent persisted records; it is
  not a keyed signature against an attacker who can rewrite both data and digest.
  Protect the database with OS access controls, backups, and deployment-level
  integrity monitoring.

## Required deployment gates before production use

1. Bind registry ownership to the deployment's authenticated owner/workspace
   policy and restrict candidate registration to trusted operator workflows.
2. Complete and compose the local inference attestation contract in
   `docs/LOCAL_INFERENCE_ARTIFACT_ATTESTATION.md`: trusted server supervision,
   loader-bound loaded-object measurement, durable single-use nonce issuance
   and consumption, lifecycle invalidation, and a fail-closed evaluation gate.
   Canonical multi-file manifest validation, local file verification, pinned
   manifest signatures and a stateless challenge-response signature verifier
   now exist as foundations, but none independently proves which weights the
   HTTP inference server actually loaded.
3. Add independently reviewed benchmark suites with dataset provenance,
   licensing, train/validation/test separation, leakage controls, semantic
   grading protocols, safety cases, and human-reviewed adjudication.
4. Record environment and dependency-lock evidence; make reports reproducible
   and preserve benchmark and candidate digests.
5. Add explicit operator review and a separately authorized promotion workflow
   with independent security, compatibility, licensing, rollback, and
   canary-release gates. Keep evaluation and promotion as separate actions.
6. Apply operational quotas, rate limits, cost ceilings, retention/deletion
   rules, audit events, and monitoring to hosted evaluation runs.

## Research interpretation

The intelligence capability catalog is a measurement plan. The current
keyword-based smoke suite does not populate its capability scores. All
intelligence dimensions remain unassessed until suitable versioned datasets,
validated graders, baselines, and independent review exist. Nothing here
constitutes an AGI or ASI capability claim.
