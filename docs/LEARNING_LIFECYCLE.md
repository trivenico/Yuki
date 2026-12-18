# Yuki Learning Lifecycle

## Runtime composition

The local worker runtime composes `OwnerLearningService` with the durable task
runtime. Completed and failed specialist tasks report only their outcome and
owner scope after the durable workflow transition commits. Learning failures
are isolated from task completion: a ledger error cannot reverse or misreport
a completed task.

The service joins the existing `LearningConsentStore`, owner-scoped `ExperienceStore`,
and owner-scoped pairwise `PreferenceStore`. Consent defaults off. It stores no prompt,
response, conversation transcript, task artifact, or credential.

## Consent and deletion

- Local-learning consent is explicit and owner-scoped.
- Model-training consent is a separate opt-in and cannot be enabled without
  local-learning consent.
- Revoking either consent scope erases that owner's experience and preference ledgers. Consent is
  persisted as revoked before deletion, so new writes are denied even if
  deletion subsequently fails and requires operator remediation.
- `python main.py learning status` returns aggregate counts for the local operator.
- `python main.py learning enable` enables local task-outcome learning only.
- `python main.py learning training-enable` is a separate opt-in for future reviewed offline training eligibility.
- `python main.py learning training-disable` or `disable` revokes consent and erases existing records.
- `learning delete` is a separate destructive operation requiring confirmation.

## Evidence-based strategy adaptation

The owner-scoped learning service can record bounded task-family, strategy-ID,
and outcome signals after a task has committed. With local-learning consent,
`strategy_recommendation()` computes aggregate success/partial/failure
rates and returns an advisory choice only after a configurable minimum sample
count (default 5). Ranking uses a conservative uncertainty-penalized score
alongside the raw weighted outcome score and sample count; it is a deterministic
heuristic, not a calibrated confidence interval or guarantee of future success.
It never dispatches or applies the strategy, changes task
permissions, stores task content, or modifies model weights. Recommendations
are owner-isolated and disappear when consent is revoked and the ledgers are
erased. Task submission can now attach a bounded task-family and strategy ID to the
immutable `task.created` event. Completion/failure records that label only
after the durable task transition commits; the task payload, prompt, result and
artifacts are never copied into the learning ledger. Reusing an idempotency key
with conflicting learning labels is rejected. Existing tasks without explicit
labels continue to record only the generic `task_runtime_v1` signal.

## Explicit task feedback

Owners may submit one 1–5 rating and an explicit correction flag for a task
that is already succeeded or failed. The authenticated actor must own the task;
feedback is stored as a content-free, versioned `task.feedback` event with
only the rating and correction flag. The workflow database serializes this
write, checks the owner and terminal state, and rejects duplicate feedback.
When local-learning consent is active, the owner learning ledger receives the
rating and a coarse outcome label. A corrected response is labeled
`user_corrected`; otherwise ratings map to success/partial/failure bands.
The authenticated generic feedback endpoint enforces the same mapping: ratings 4–5 are success, 3 is partial, and 1–2 are failure; callers cannot submit an inconsistent outcome label. This is subjective owner feedback, not a verified execution metric. If the
separate learning ledger is unavailable, the durable task event remains the
source of truth until reconciliation runs. Each experience record now carries
an optional source-event identity. Workflow completion/failure and feedback
pass a stable task/event/version key; replaying the same source event is
idempotent under the owner lifecycle lock. Schema v1 ledgers are read and
upgraded in memory to schema v2, with the next write persisting the new field.
This makes replay safe, but a background reconciliation scanner/worker that
discovers missing signals is still required.
No free-text explanation, prompt, result, or artifact is collected.

## Offline pairwise strategy recommendations

`OwnerLearningService.preference_recommendation()` ranks strategy identifiers from explicitly consented pairwise comparisons. Each comparison contributes one win to the preferred strategy and one loss to the rejected strategy. A strategy must meet the configured minimum number of comparisons before it can be recommended. The result is a deterministic aggregate heuristic, not a causal estimate or guarantee. It is advisory only: it does not alter a task plan, invoke a handler, bypass approval, or change model weights. Recommendations are isolated by owner and task family, and are unavailable after local-learning consent is revoked.

## Training boundary

This runtime does not train models, export datasets, fit reward models, or
modify production weights. Training eligibility is a consent label only.
Any future offline training workflow must add reviewed export, provenance,
PII/secret screening, retention and deletion propagation, immutable train/test
splits, reproducible runs, evaluation gates, human promotion approval, model
cards, and rollback.

## Current limitations

Legacy specialist tasks without explicit task-family and strategy labels still
use the generic `workflow` / `task_runtime_v1` signal. Explicit ratings are
available through the TaskRuntime service method, but an authenticated HTTP
feedback route and durable learning-ledger reconciliation worker are not yet
composed.
Hosted API learning integration remains a separate authenticated-owner
composition task. Local CLI consent currently applies to the local operator
scope only. Preference comparisons are available through the owner-scoped
service API but are not yet collected by a chat feedback UI.


## Supervised reconciliation worker

`automation.learning_reconciliation.LearningReconciliationWorker` is a
bounded, explicitly invoked worker wrapper around the durable TaskRuntime
reconciler. A trusted host scheduler supplies owner identifiers, and the worker requires
a separate owner-authorization callback that must return exact `True` for each
owner before processing. TaskRuntime independently enforces the
`learning:reconcile` permission, so the worker callback is not the sole policy
gate. The worker does not enumerate accounts or infer owner identity. Each pass is limited by a maximum owner count and a per-owner event
page size. Duplicate owner identifiers are collapsed within a pass, and the total input scan is bounded even when a supplied iterator repeats the same owner indefinitely.

A reconciliation error aborts the pass and is surfaced to the supervisor so it
can alert and decide when to retry. Per-owner compare-and-swap cursors and
source-event idempotency make retrying a failed page safe. The worker never
executes tasks, starts itself, creates a background thread, changes task
permissions, or modifies model weights. Its `close()` method prevents future
runs; the host retains responsibility for scheduling, health monitoring,
alerting, retention and shutdown ordering.

This is a callable worker primitive, not yet a production scheduler or
automatically running background service. It must be connected to an approved
host scheduler with explicit owner enumeration, operator-visible health and
bounded retry policy before production activation.


## Explicit host supervisor

`automation.learning_reconciliation_supervisor.LearningReconciliationSupervisor`
provides an opt-in process-local lifecycle around the bounded worker. Constructing
it does not start a thread; the trusted host must call `start()` explicitly and
supply an owner-source callback backed by its authenticated account registry.
The worker's per-owner authorizer and TaskRuntime's `learning:reconcile`
permission remain independent authorization gates.

The supervisor runs one bounded pass at a time, records aggregate health
counters and timestamps, applies capped exponential backoff after failures,
and stores only a stable error category (not exception text or owner IDs) in
health state. `stop()` requests cooperative shutdown and joins the thread;
if the timeout expires, it raises and does not close the worker underneath a
still-running thread. The host must surface health and shutdown failures to an
operator.

This is a reusable opt-in lifecycle primitive, not yet composed into
`api.launcher` or a production service manager. A production deployment still
needs a trusted owner enumerator, durable scheduling/leader coordination,
operator alert delivery, process restart policy, and deployment-specific
shutdown integration. No background thread starts by default.


The built-in authentication service now exposes
`list_active_user_ids(after_user_id, limit)` for trusted maintenance code. It
returns only enabled account IDs, in stable bounded pages, without usernames or
roles; disabled accounts are excluded. This is an enumeration primitive, not
authorization: each ID still requires the worker's owner authorizer and
TaskRuntime's independent permission check. The API launcher does not yet
compose an owner enumerator or start this supervisor. Multi-instance leader
coordination and durable page scheduling remain prerequisites before automatic
production operation.


## Host-only reconciliation authorization

TaskRuntime now requires a dedicated `learning_reconciliation_authorize(owner_id)`
callback for ledger reconciliation. This is intentionally separate from the
interactive task authorization callback: granting an owner permission to read,
create, approve or manage tasks cannot grant background maintenance authority.
The callback is supplied only by trusted host composition, must return exact
`True`, and exceptions fail closed. The worker's owner authorizer remains an
independent second check. In a private single-owner deployment, the host should
bind this callback to the one configured owner identity and the local/cloud
service lifecycle; do not expose it as a user-controlled API parameter.


## Private single-owner deployment boundary

The canonical local web launcher now constructs `BuiltInAuthService` in
`single_owner_mode`. Initial administrator bootstrap remains one-time; later
account creation is rejected inside an immediate SQLite transaction, so two
concurrent signup attempts cannot race to create a second account. Startup
checks existing account count and refuses a legacy workspace containing more
than one account rather than silently selecting an owner. This does not replace
session authentication or device pairing: enrolled Windows devices remain
separate device principals, not additional human accounts. Deployments that
intentionally need multiple human accounts must use a separately reviewed
composition, not this private launcher.


## Opt-in hosted reconciliation lifecycle

The private local launcher can compose the bounded learning worker only when
`YUKI_ENABLE_LOCAL_LEARNING_RECONCILIATION=true` is explicitly set. Enabling it
requires exactly one active owner and a configured local-learning consent grant.
The owner source rechecks the one-owner invariant and consent before every batch;
the worker and TaskRuntime each apply their own owner authorization. The worker
is started only from ASGI lifespan startup and is closed through the application
resource lifecycle at shutdown. Startup failures are reported without exposing
exception details and trigger resource cleanup. The default remains disabled;
strict/production security mode does not compose this local-learning supervisor.
The supervisor is process-local, so do not run multiple web workers with it
until durable cross-process leader coordination is implemented.


## Single-host maintenance lease boundary

The opt-in reconciliation supervisor can use a SQLite lease stored under the
private workspace. It prevents ordinary concurrent acquisition across processes
sharing the same SQLite database and records a monotonically increasing lease
generation when an expired lease is taken over. The store uses the private SQLite
path helper, WAL mode, a bounded busy timeout, and explicit transactions.

This is **single-host coordination only**. It is not distributed consensus and
must not be placed on an arbitrary network filesystem or treated as OCI
multi-host leadership. Lease validity checks are observations; they are not an
atomic fence for writes to the separate learning database. A paused process can
therefore still present a cross-store stale-write race if it resumes at an
unfortunate point. Do not run multiple web workers or multiple hosts with this
supervisor until lease generation is enforced atomically at the learning-write
and cursor-advance transaction boundary. The current integration is a defensive
single-host duplicate-start guard, not a claim of fully fenced distributed HA.


Pairwise preference records now support an optional bounded source-event identity. Replaying the same durable event with identical comparison fields is idempotent; reusing its identity for a different comparison is rejected. Preference ledger schema v1 is read compatibly and upgraded in memory to schema v2, with the next write persisting null identities for legacy rows. This prevents retry-driven duplicate comparisons when a caller supplies a stable event key. Callers that omit the key retain append semantics; hosted API/task-event composition must pass a stable identity before claiming end-to-end replay protection.
