# Phase 91 — specialist integration with authorized read-only tools

## Scope

This phase adds an explicit adapter that lets a specialist task request bounded reads from Yuki's existing workspace tool registry. The adapter is designed for the current text-only specialist provider and durable worker model; it does not introduce autonomous model-driven tool calling.

## Request contract

The task argument is a JSON object with:
- `task`: required bounded text describing the analysis.
- `tool_calls`: optional list of at most five calls. Each call has exactly `name` and `arguments`.

Only registered tool names explicitly present in the adapter's allow-list are accepted. The caller supplies a trusted principal resolver from server/service configuration; actor identity and permissions are never accepted from task JSON. The underlying tool registry independently checks trust, `workspace:read`, safe paths, output bounds, and audit availability.

## Safety boundaries

- Read-only tools only: list, read, and search.
- No write, shell, process execution, network access, or Git mutation.
- Model output is plain text; the adapter never executes tool calls suggested by the model.
- Workspace content and task descriptions are untrusted data and are labelled as such in the provider prompt.
- At most five calls; task input, per-result size, total evidence size, and provider output are bounded.
- Tool denials, malformed calls, and unavailable audit logging fail closed.
- Worker tasks remain subject to the existing task authorization and approval gate. Use approval for sensitive or business-impacting requests.

## Integration

Construct the adapter with an already-selected provider, an `AuthorizedReadOnlyTools` instance, and a trusted service-principal resolver. Register the returned callable under the intended specialist ID in `SpecialistTaskWorker.handlers`. The workflow request must serialize its task and explicit read calls using the contract above.

## Validation

The dedicated test suite covers authorized file reads and search, allow-list enforcement, missing permission, untrusted principals, path traversal/secret-file rejection, malformed/oversized call batches, and provider failures. CI runs the adapter, worker, authorized-tool, runtime, and workflow-safety tests on Python 3.11 across Ubuntu, macOS, and Windows. Merge only after exact-head checks and repository quality gates pass.


## Checkpoint recovery operator reviews

The read-only checkpoint recovery assessment can now be followed by an explicit,
authenticated operator review. The admin-only
`POST /v1/specialist-tool-audit/notification-reconciliation/checkpoint/restore/reviews`
endpoint accepts the same bounded 1–25 archive receipts plus a decision
(`approved_for_manual_recovery`, `rejected`, or `deferred`) and a bounded,
non-secret evidence reference. The server re-runs verification; it does not
trust a client-supplied assessment. Approval requires an authenticated candidate
and no conflicting signed sequences.

Reviews are stored in a separate append-only SQLite table with UPDATE/DELETE
triggers. Each row records the authenticated actor, decision, evidence reference,
recommendation, candidate sequence/hash, timestamp, and SHA-256 digest of the
full canonical assessment. Admins can list the latest 1–100 reviews through the
matching GET endpoint. These review rows are deliberately separate from the
notification reconciliation hash chain; they do not mutate that chain or the
notification outbox.

An approval means only that an operator has approved a candidate for a separately
controlled manual recovery procedure. It does not restore or promote a database,
replay notifications, authorize provider delivery, or guarantee that a recovery
will succeed. Any future restore executor must be a distinct, explicitly
authorized workflow with its own backups, dry-run, validation, and approval gates.


## Independent recovery gate

A second, distinct admin operator can record an independent recovery gate through
`POST /v1/specialist-tool-audit/notification-reconciliation/checkpoint/restore/gates`.
The gate must reference an existing `approved_for_manual_recovery` review and
requires three bounded evidence references: verified backup, successful isolated
restore rehearsal, and isolated environment. The API derives the approver identity
from the authenticated session. The approver must differ from the original reviewer.
The store rejects a failed rehearsal and allows only one gate per review.

Gate records are stored in a separate append-only SQLite table with UPDATE/DELETE
triggers. They bind the original review's candidate sequence, checkpoint hash, and
full-assessment digest to the independent approver and evidence references.
Admins can list the latest 1–100 gates. These references are operator attestations:
the service does not independently inspect backup media or validate the rehearsal
environment. Evidence must be checked through the organization's trusted backup
and recovery procedures.

A recorded gate authorizes consideration of a separately controlled manual recovery
procedure only. It does not invoke a restore executor, alter production state, replay
notifications, or grant provider credentials. No automated restore executor is
implemented by this slice.
