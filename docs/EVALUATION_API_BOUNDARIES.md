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
- The trusted `artifact_verifier` is deployment code and must hash the actual
  loaded artifact bytes and compare them with `candidate.artifact_digest`.
  The registry does not itself locate, load, or hash model files. Adapter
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
2. Implement and test artifact loading plus digest verification against the
   exact bytes used by inference; fail closed on mismatch or unavailable files.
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
