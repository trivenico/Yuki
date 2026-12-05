# Owner-confirmed independent review reconciliation API

The authenticated endpoint

`POST /v1/independent-reviews/{review_id}/reconcile`

accepts exactly:

```json
{"confirm": true}
```

The owner identity is derived from the authenticated session. The request
cannot supply an owner, reviewer, outcome, decision digest, evidence manifest,
or task identifier.

The API invokes the injected `IndependentReviewReconciler`, which loads the
owner-scoped approved proposal and immutable decision from their authoritative
stores. The coordinator revalidates mission scope and authoritative task state
before persisting semantic review status.

Responses expose only the reconciliation result and explicit flags indicating
that no task was dispatched or retried. The endpoint does not approve a review
task, run a reviewer, or bypass either evidence-integrity or semantic-review
checks.

Configuration is explicit: the embedding application must construct and inject
an `IndependentReviewReconciler` into `build_conversation_runtime`. If it is
not configured, the endpoint returns service unavailable rather than implying
that reconciliation occurred.

Expected errors:
- `400`: malformed request or invalid reconciliation data
- `401`: no valid authenticated session
- `403`: owner lacks review reconciliation permission
- `404`: owner-scoped proposal or decision does not exist
- `409`: mission or review state changed and reconciliation is no longer valid
- `503`: reconciler is not configured

The endpoint is an explicit owner action. A successful reconciliation records
review state only; it does not start downstream execution. The normal JARVIS
delegation loop remains a separate, explicit operation.