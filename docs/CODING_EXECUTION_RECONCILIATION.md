# Coding execution attempt reconciliation

The privileged coding-execution API exposes attempt metadata and appends operator reconciliation decisions.

## API

- `GET /v1/coding-executions/attempts?state=reserved&limit=50` lists bounded attempt metadata.
- `GET /v1/coding-executions/attempts/{attempt_id}` returns one attempt, correlated hash-only evidence, and reconciliation history.
- `POST /v1/coding-executions/attempts/{attempt_id}/reconcile` appends a decision:
  - `confirmed_completed`
  - `confirmed_not_executed`
  - `inconclusive`

The POST body accepts `resolution`, optional `evidence_reference`, and optional bounded `notes`. A completion decision requires correlated execution evidence or an external evidence reference. The authenticated actor ID is taken from the session and recorded as the operator; it is never accepted from the request body.

## Authorization and safety

Only authenticated `admin` and `operator` roles with the explicit `coding:attempts:read` and `coding:attempts:reconcile` permissions can use this API. Regular users are denied. Coding tasks do not yet have owner fields, so the API intentionally does not expose these records to per-user principals.

Reconciliation appends an audit record and does not alter the attempt state, execution key, approval, or replay eligibility. Even a `confirmed_not_executed` decision does not reuse the old execution key; any new attempt requires a new key and fresh approval. An uncertain attempt is never silently retried.

The reconciliation history is operational audit data in the same private SQLite database; it is not cryptographically immutable. Deployments must protect database access, backups, retention, and operator access. SQLite remains a single-host/local-filesystem design, not distributed coordination.
