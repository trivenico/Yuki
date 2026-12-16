# Evaluation API boundaries

Status: authenticated evaluation execution is implemented as an optional hosted
API composition. This document describes what that composition proves and what
it does not prove.

## Current execution path

- `AuthenticatedEvaluationAPI` exposes `POST /v1/evaluations/runs`,
  `GET /v1/evaluations/runs`, and owner-scoped run retrieval.
- The API resolves the bearer session and derives the owner from the
  authenticated principal. Request bodies cannot supply an owner, provider,
  model identity, or evaluation report.
- A caller selects a benchmark revision by ID, version, and expected SHA-256
  digest, plus a candidate identifier. The server-side
  `EvaluationService.adapter_for_candidate` callback constructs the trusted
  adapter; the client cannot submit a callable or provider configuration.
- The run store enforces owner-scoped idempotency, bounded claims, immutable
  reports, and durable retrieval.
- Runtime composition is optional: `build_conversation_runtime` only wraps
  the application with this API when an `EvaluationService` is supplied.

## What this does not establish

- The callback is an injection point, not itself a durable candidate registry.
  Deployments must implement candidate ownership, immutable model/version
  identity, artifact digest verification, provider authorization, and
  availability checks in that resolver.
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

## Required deployment gates before production use

1. Supply a server-owned candidate registry with immutable candidate versions,
   artifact digests, owner/workspace authorization, and lifecycle state.
2. Bind each candidate to a server-constructed adapter and enforce provider
   credentials, data classification, capability policy, and transport-level
   deadlines.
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
