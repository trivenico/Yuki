# Canonical mission aggregate

The mission aggregate is stored in the same SQLite database file owned by
`WorkflowRunStore`. It is not a second task journal and does not create a
parallel database. The aggregate persists mission identity, owner, canonical
plan ID and DAG, subtask state, task links, monotonic mission version, active
decision digest, and reconciliation idempotency records.

## Current contract

- `MissionStore` is constructed from an existing `WorkflowRunStore`.
- Mission creation is owner- and plan-bound and validates a bounded acyclic DAG.
- A subtask can be linked only to an owner-matched workflow task; dependencies
  must already be marked succeeded.
- Linking a task increments the mission version.
- `mark_source_task_succeeded()` is the owner-authorized recovery boundary for a crash between workflow completion and mission-state projection. It re-reads the exact linked task's authoritative state in a write transaction, advances only a still-running subtask whose task is durably succeeded, and treats an already-succeeded projection as an idempotent no-op.
- Recovery rejects unlinked or superseded task IDs, non-owner access, and workflow tasks that are queued or still running; it never infers success from output or caller-supplied claims.
- Successor reconciliation runs in one `BEGIN IMMEDIATE` transaction. It
  checks owner, mission and plan identity, expected version, predecessor active
  decision digest, and succeeded source task before updating the active decision,
  subtask state, mission version, and idempotency ledger.
- Exact retries return the original receipt without applying another version
  increment. Reusing the key with a different payload conflicts.

## Important integration boundary

This store is a persistence primitive, not a complete production mission
service. The application must still supply authenticated owner authorization,
create/link missions from its trusted planner and task-enqueue flow, and update
subtask lifecycle from authoritative task events. Successor proposals and
immutable decisions now persist `mission_id`, and the composition routes
verified decisions through this store. Deployment still depends on trusted live
scope adapters supplying the authoritative mission identity and on the
application wiring task lifecycle events to the mission aggregate.

Do not expose `MissionStore` directly to model-generated arguments. Route
operations through authenticated application services and trusted adapters.


## Successor review mission identity binding

Successor proposals and immutable reviewer decisions now persist `mission_id`; the canonical evidence-manifest digest includes it, and the lifecycle pipeline compares proposal and decision mission IDs before evidence verification or reconciliation. Existing proposal/decision schemas receive additive nullable-column migrations. Legacy rows without a mission ID fail closed on read rather than being assigned a guessed mission. Trusted predecessor/reviewer scope resolvers must supply the authoritative mission ID. The production composition now constructs MissionStore over the existing WorkflowRunStore database and routes verified decisions directly through its transactional reconciliation CAS. The mission authorization adapter is mandatory; live predecessor, reviewer, and evidence scope adapters must supply the same authoritative mission ID. The pipeline does not accept an arbitrary reconciliation callback from the application composition.


## Cross-agent evidence snapshots

`automation/mission_evidence_store.py` adds immutable, owner-scoped snapshots over the canonical mission and workflow database. Capture requires mission-read authorization and task-read authorization for each linked task. Only succeeded workflow tasks with a valid version-1 text-only `SpecialistResult` envelope are included. The result specialist must match the trusted executor assignment in the canonical mission plan. Unlinked or unfinished subtasks remain explicitly incomplete.

Snapshots preserve task IDs, specialist IDs, output text, declared evidence basis and limitations. They always record `verified_externally=false`, require human review, and mark conflict review as not performed. A specialist's text is a contribution, not an approval or independently verified fact. The snapshot digest is SHA-256 over canonical JSON; rows are append-only at the SQLite application layer, not tamper-proof against a database administrator. Capture is idempotent per mission/key and rejects key reuse when mission version or evidence changes. The evidence store must share the exact SQLite database path used by MissionStore and TaskRuntime.

This component is a persistence and aggregation primitive, not a hosted API, agent scheduler, conflict adjudicator, or autonomous approval mechanism. Host applications must continue to enforce workspace authorization and route approval decisions through the existing review workflow.


## Independent specialist review ledger

`automation/mission_review_store.py` adds an append-only review ledger over immutable mission evidence snapshots. Review submission requires both mission-level authorization and a trusted reviewer-assignment callback. The reviewer identity must be independent of every specialist represented in the snapshot. Review evidence references are restricted to task and subtask IDs already present in that snapshot.

Supported dispositions are `agree`, `disagree`, and `needs_more_evidence`. Each reviewer may submit one immutable assessment per snapshot; idempotent retries return the original review, while changed retries and second submissions conflict. Review rationale and references are bounded. Read reports are owner-scoped and preserve each reviewer's individual assessment.

The aggregate status is descriptive only: disagreement is surfaced as `conflicting_assessments`; a request for more evidence is surfaced separately; one review is labelled `single_independent_review_no_approval_granted`; multiple agreeing reviewers are labelled `reviewers_agree_no_approval_granted`. There is no majority-vote score, confidence-weighted truth claim, automatic adjudication, or approval grant. Every report retains `approval_granted=false` and `human_review_required=true`. The trusted host must separately route any approval through the existing authorized review workflow.

The review store shares the mission evidence SQLite database. Append-only SQLite triggers protect against ordinary application mutation, but do not provide tamper-proof storage against a database administrator. This is a persistence primitive; no public API, reviewer scheduler, or automatic specialist invocation is added by this change.


## Independent specialist reviews and human conflict resolution

`MissionEvidenceStore` captures immutable, owner-scoped snapshots of completed
specialist task results. `MissionReviewStore` records independent specialist
assessments against those snapshots. Reviews are observations, not votes,
approvals, or proof of external truth. Contributors cannot review their own
snapshot, and review references are constrained to task/subtask identifiers
inside the snapshot.

`MissionConflictResolutionStore` records a separate human disposition when
the snapshot has conflicting assessments or an additional-evidence request.
A human may select one review for a downstream workflow, request more evidence,
or defer. Selection never deletes or edits dissenting reviews. Both review and
resolution records are append-only at the application/SQLite-trigger layer;
this is not tamper-proof against a database administrator.

The resolution store requires two independent trusted callbacks: mission
authorization for the requested action and a human-approver authorization
decision bound to the exact actor, mission, and snapshot. Callback failures
deny the operation. Resolution records are idempotent and preserve the
selected review identifier and human rationale. Reports explicitly state that
dissent is preserved, source reviews are unchanged, external verification is
not established, and no general approval is granted. Any consequential
workflow approval remains a separate host-controlled authorization boundary.


## Read-only mission orchestration projection

`MissionStore.list_subtasks()` exposes bounded, owner-authorized assignment,
dependency, state, and source-task metadata. `MissionOrchestrationService`
combines that canonical state with owner-authorized task runtime reads to
produce a readiness projection: ready, dependency-blocked, running, succeeded,
needs-work, cancelled, failed execution, or unavailable execution.

The projection does not create, claim, approve, dispatch, retry, or complete
tasks. It reports ready subtask IDs as information only; a separate trusted
scheduler/dispatcher must enforce current authorization, task policy, lease
fencing, resource limits, and approval before any execution. The report is
bounded to the canonical 200-subtask mission limit and exposes no task output,
credentials, or exception details. It requires mission and task stores to share
the same SQLite database. No HTTP endpoint or background scheduler is created
by this module.


## Bounded mission task preparation

`MissionExecutionCoordinator` materializes currently ready mission subtasks as
durable, owner-scoped queued workflow tasks. The host must provide a trusted
specialist-to-task-definition resolver, a mission coordination authorization
callback, and a fresh per-subtask policy callback. Every callback must return
exact `True`; exceptions and denials fail closed. The resolver returns only a
bounded workflow name, allowlisted workflow step definitions, and optional
registered execution-spec identity. It cannot supply an import path or process
handler.

Task creation uses a deterministic idempotency key bound to owner, mission and
subtask. If the process stops after task creation but before mission linkage,
a retry reuses the same workflow task and completes the link rather than
creating duplicate work. Mission readiness and dependencies are re-read before
each task is prepared. Batches are limited to 20.

This is task preparation, not execution. Newly prepared tasks remain queued and
unapproved. The coordinator never calls task approval, claim, worker execution,
retry, or completion APIs. The existing authenticated approval and gate-first
worker lifecycle remains a separate boundary. The orchestration projection
distinguishes queued tasks awaiting approval from actively running tasks and
succeeded tasks awaiting mission reconciliation. No HTTP endpoint or scheduler
is created here; the authenticated host must decide when to invoke the service.

Specialist task definitions are additionally constrained to a workflow name
prefixed with the exact assigned `agent-{specialist-id}-` identity and exactly
one `emit` step with `requires_approval=True`. This matches the existing
text-only `SpecialistTaskWorker` dispatch contract and prevents a trusted
resolver mistake from routing one specialist's task to another handler or
creating an unapproved specialist task. Gate-first coding tasks remain a
separate worker path and are not implicitly routed through this text-only
coordinator.


## Mission-scoped specialist worker claims

`MissionSpecialistWorker` is the execution-side counterpart to task preparation.
Before claiming anything, it requires a trusted host assignment authorization and
loads the mission's bounded task-link set. It considers only links assigned to
its exact specialist ID, verifies the task owner matches the mission owner, and
checks the workflow name and single approval-gated text-only `emit` step.

The worker then claims that exact task ID. `WorkflowRunStore.claim_task`
performs the state transition under `BEGIN IMMEDIATE` and rechecks the approval
digest/session fields in the same transaction. The new `TaskRuntime.claim_task`
method applies the normal `task:claim` authorization before invoking that
atomic claim. This avoids the unsafe pattern of globally claiming an arbitrary
queued task and validating its mission assignment afterward.

The worker receives exactly one specialist handler, produces the existing
bounded `SpecialistResult` envelope, and completes or fails only while its
lease remains current. It does not approve tasks, execute coding steps, bypass
the gate-first coding worker, or reconcile mission success. The host remains
responsible for supplying a service actor with narrowly scoped task permissions,
a trusted assignment authorizer, worker lifecycle supervision, lease-duration
sizing, and any process/provider timeouts. This service is not automatically
scheduled or exposed as an API endpoint.


Mission specialist handlers are invoked only through a mandatory host-supplied
`execute_bounded(handler, input, timeout_seconds)` adapter. The worker itself
does not pretend a synchronous Python callback is interruptible. Production
hosts must implement this adapter with enforced execution deadlines and the
appropriate process/resource isolation; a thread timeout that leaves the handler
running is not sufficient. Tests may inject an inline executor solely to verify
worker state transitions.


## Mission worker supervision and crash recovery

`MissionWorkerSupervisor` runs a finite, host-invoked cycle over a fixed mapping
of specialist IDs to `MissionSpecialistWorker` instances. It verifies that every
worker uses the exact configured MissionStore and TaskRuntime, requires a
trusted mission-level supervision authorization callback, and enforces a
1–100 task budget with cooperative stop checks between worker invocations.

At cycle start it reconciles already-succeeded linked workflow tasks whose
mission subtask is still running. This repairs the crash window after durable
workflow completion without rerunning the specialist handler. During execution,
only the worker registered for the exact assigned specialist can claim that
task; successful workflow state is then reflected into the mission aggregate
through the existing owner-authorized transactional success method. Failed and
cancelled tasks remain visible as execution outcomes and are not automatically
retried or approved.

The report contains bounded aggregate counts, mission version/status, and
remaining ready subtask IDs. It omits task outputs and exception details.
Cooperative stop does not terminate an in-flight handler. The supervisor creates
no background scheduler, queue, or API endpoint; the host must invoke it under
its managed lifecycle and provide the mandatory bounded execution adapter
described above. Independent evidence capture, review, and human acceptance
remain separate stages.


For deployment, the supervisor's `owner_id` must be resolved from an authenticated
principal by trusted host code; it must never be copied from a model prompt,
request body, or queue payload. The worker service actor needs only the task
capabilities required for its lifecycle (`task:read`, `task:claim`,
`task:complete`, and `task:fail`) plus the mission read/linkage capabilities
required by its configured adapters. The mission owner authorization callback
must separately permit the owner-scoped `mission:task:complete` reconciliation
operation. These are host configuration responsibilities, not inferred from
worker IDs.


The final claim boundary is transactional: `TaskRuntime.claim_mission_task`
authorizes the worker's `task:claim` capability, then
`MissionStore._claim_assigned_task` rechecks mission ownership, active mission
status, exact task/subtask/specialist linkage, approval digest, workflow type,
and every dependency state inside the same `BEGIN IMMEDIATE` transaction
that acquires the workflow lease. This closes the race where a predecessor
could be invalidated by review after an earlier readiness read but before a
dependent specialist task was claimed. The host mission authorization adapter
must allow `mission:task:claim` for the trusted mission owner.


## Mission evidence and review quality gate

`MissionQualityGateService` combines the immutable evidence snapshot, independent
review ledger, and human conflict-resolution ledger into one read-only,
owner-scoped quality projection. By default it requires two independent
reviewers. An incomplete snapshot blocks progression; no reviews requests
independent review; one review requests another reviewer; unresolved
disagreement or a request for more evidence routes to human conflict
resolution. A human-selected assessment remains pending separate mission
acceptance, and a request for more evidence requires a new snapshot.

The projection reports its next required action and preserves reviewer
dispositions, human resolutions, evidence digest, and outstanding subtasks.
Agreement is not proof of truth. A human resolution is not general mission
approval. Every report explicitly states `externally_verified=false`,
`approval_granted=false`, and `mission_accepted=false`; no state is mutated
and no agents are dispatched. The service requires the exact same evidence,
review, and resolution store instances and shared SQLite database. The host
still owns reviewer scheduling, new-evidence preparation, and the separate
authorized mission-acceptance workflow.


## Authenticated mission evidence API

`api/mission_quality.py` exposes owner-scoped evidence operations through a
live built-in bearer session:

- `POST /v1/missions/{mission_id}/evidence-snapshots` captures a snapshot.
  The request body must be empty and an `Idempotency-Key` header is required.
  New captures return 201; exact retries return 200. The response contains
  snapshot identity, digest, status, and bounded completeness metadata only.
- `GET /v1/missions/{mission_id}/evidence-snapshots/{snapshot_id}` returns the
  owner-authorized immutable snapshot.
- `GET /v1/missions/{mission_id}/evidence-snapshots/{snapshot_id}/quality`
  returns the read-only quality gate projection. The mission path is checked
  against the snapshot's canonical mission identity.

The API derives owner identity exclusively from the authenticated session.
It does not accept owner IDs, reviewer IDs, approvals, task IDs, or output
payloads from the request. It uses no-store/nosniff headers and sanitized
errors. The optional runtime integration requires both a concrete
`MissionEvidenceStore` and a `MissionQualityGateService` using that exact
evidence store; host code must construct the review and human-resolution
authorization callbacks before mounting the API. No reviewer dispatch,
human acceptance, or background scheduling is performed by these routes.


## Durable independent reviewer assignments

`MissionReviewAssignmentStore` adds an append-only assignment ledger for
evidence snapshots. A trusted host chooses reviewer identities; assignment
requires `mission:review:assign`, a complete owner-authorized snapshot,
reviewer eligibility from the configured `MissionReviewStore` policy, and
exclusion of every specialist who contributed to the snapshot. Batches are
bounded to ten reviewers and idempotent. Conflicting reassignments and
idempotency-key reuse with different reviewer sets are rejected.

Assignments do not create dispositions, deliver notifications, or count as
completed reviews. The host remains responsible for dispatching review work.
For deployments that need strict assignment enforcement, construct
`MissionReviewStore` with `reviewer_assignment_check` wired to the assignment
store's `is_assigned` method. In that configuration, an otherwise eligible
reviewer cannot submit until assigned. Reviewer authorization is still
rechecked at submission time, so revoked eligibility fails closed. Existing
deployments that omit this optional callback retain their prior explicit
reviewer-authorization behavior.


`MissionReviewAssignmentCoordinator` can build the roster from a trusted
host candidate resolver. It inspects at most 50 candidates, excludes snapshot
contributors, existing assignees, and reviewers who already submitted, and
selects only candidates that pass the review store's current eligibility
callback. It fails if the requested independent reviewer count cannot be
filled. Exact batch retries return the persisted assignments without resolving
a new roster. This coordinator records assignments only; it does not launch
workers or synthesize review decisions.


## Evidence-bound mission remediation proposals

`automation/mission_remediation_store.py` records bounded, immutable
remediation proposals against an exact evidence snapshot and mission version.
The supported categories are fixed: `missing_evidence`,
`execution_failed`, and `review_rework`. A proposal is accepted only when
the target subtask is present in the corresponding incomplete/failed snapshot
list, or is currently in the canonical `needs_work` state. The mission version
must still match the snapshot at proposal time.

A proposal stores the snapshot digest, mission version, target subtask, and
trusted assigned specialist. It does not accept task definitions, prompts,
commands, handler names, or arbitrary execution payloads from the caller.
Proposal creation is owner-scoped, authorized, and idempotent.

A separate human decision ledger records `approved` or `rejected`. The
decision actor must differ from the proposal author and pass both the
configured mission authorization callback and explicit human-approver callback.
Before recording a decision, the store rechecks the immutable snapshot digest,
mission version, and remediation justification. A stale proposal cannot be
approved. A proposal receives at most one terminal decision; exact retries are
idempotent and conflicting retries fail.

Approval is not execution authorization by itself: no task is created, queued,
approved in the workflow engine, or dispatched by this store. A later executor
must independently revalidate current mission state, authorization, task
policy, and the exact proposal decision before materializing work. Rejected
proposals remain auditable. Proposal and decision rows have SQLite
application-level append-only triggers; these are not tamper-proof against a
database administrator.


## Approval-gated remediation task preparation

`automation/mission_remediation_execution.py` composes the immutable
remediation decision with the existing mission and task runtimes. It requires
the exact configured `MissionRemediationStore`, `MissionStore`,
`TaskRuntime`, and `MissionOrchestrationService` instances and trusted host
callbacks for specialist task-definition resolution, execution authorization,
and a fresh policy decision.

Preparation requires an approved decision, intact evidence digest, active
mission, unchanged mission version, unchanged specialist assignment, completed
dependencies, and an eligible `pending` or `needs_work` subtask. A failed
task whose mission subtask remains `running` is deliberately not reset or
replaced by this coordinator; it needs a separately audited canonical mission
state transition first.

The trusted resolver receives only the assigned specialist, acceptance
criteria, and fixed remediation category. Its result is constrained to one
approval-gated `emit` step and a specialist-bound task name. The workflow task
uses a deterministic proposal/decision idempotency key, is linked to the
canonical subtask, and remains queued. A lost response after linkage can be
replayed only when the exact deterministic task is still the current subtask
link and the mission version reflects only that linkage.

This coordinator never approves, claims, executes, retries, or completes the
task, and never accepts caller-supplied commands, handler paths, or task
definitions. The task's normal workflow approval and execution gates remain
mandatory. Mission acceptance remains a separate human decision.


## Mission recovery intelligence

`automation/mission_recovery_intelligence.py` adds a read-only, rule-based
diagnosis layer over the canonical mission orchestration projection and
optional immutable evidence snapshots. It classifies observable states such
as execution failure, unavailable task records, workflow/mission
reconciliation gaps, dependency blockage, review rework, pending approval,
cancellation, and work not yet started.

Each finding includes the assigned specialist, observed orchestration state,
fixed category, severity, unmet dependencies, and a bounded recommended next
action. The engine does not inspect exception text, task output, credentials,
or arbitrary provider payloads. It does not claim root cause: every finding
marks `root_cause_verified=false`. Recommendations are hypotheses for
operator triage, not verified diagnoses.

Diagnoses are immutable, owner-scoped, SHA-256 integrity checked, and
idempotently persisted in the same SQLite database as the mission aggregate.
When a snapshot is supplied, it must belong to the requested mission and
match the current mission version. An optional quality-gate dependency adds
the current snapshot review status and next action; it does not change review
or acceptance state.

The authorization callback must grant `mission:recovery:diagnose` for
creation and `mission:recovery:read` for retrieval. The engine performs no
task creation, retry, approval, dispatch, state transition, or mission
acceptance. All consequential recovery remains behind the separate
remediation proposal, human decision, and approval-gated task preparation
boundaries. SQLite append-only triggers are application-level protections,
not tamper-proof against a database administrator.


## Immutable mission recovery planning

`automation/mission_recovery_planning.py` converts a durable, owner-authorized
recovery diagnosis into a bounded plan using fixed rules keyed by observed
diagnostic category. Each step carries the canonical subtask and specialist,
observed state, unmet dependencies, acceptance criteria, multiple bounded
recovery options, a recommended first option, a coarse risk assessment, success
criteria, and verification steps.

Plans bind the exact diagnosis ID and SHA-256 digest, mission ID/version, and
optional evidence snapshot ID/digest. The planning engine rechecks that the
mission is still active at the diagnosis version before persistence and again
inside the write transaction. Plans are owner-scoped, integrity-checked,
idempotent, and protected by application-level append-only SQLite triggers.

The engine is deterministic and deliberately does not inspect free-form task
output, exception messages, or model-generated commands. Risk levels describe
fixed operational categories, not a verified impact analysis. Root cause and
external truth remain unverified. The plan records
`automatic_actions_taken=0`, `execution_started=false`, and
`mission_accepted=false`.

Plans are recommendations, not executable task definitions. The engine does
not approve workflow tasks, enqueue work, dispatch specialists, mutate mission
state, or grant mission acceptance. A host must separately authorize and route
any selected remediation through the existing remediation proposal, human
decision, fresh execution-policy, and approval-gated task-preparation
boundaries. The canonical mission CI workflow discovers this test module via
the `test_mission*.py` pattern.


## Authenticated mission recovery API

`api/mission_recovery.py` exposes the diagnosis and planning ledgers through
live built-in bearer sessions. The API derives the owner exclusively from the
authenticated session and uses strict bounded JSON bodies and idempotency
headers:

- `POST /v1/missions/{mission_id}/recovery-diagnoses` creates a diagnosis;
  its only optional field is an owner-authorized `snapshot_id`.
- `GET /v1/missions/{mission_id}/recovery-diagnoses/{diagnosis_id}` reads an
  owner-scoped diagnosis.
- `POST /v1/missions/{mission_id}/recovery-plans` creates a plan from exactly
  one `diagnosis_id` field.
- `GET /v1/missions/{mission_id}/recovery-plans/{plan_id}` reads an
  owner-scoped plan.

Responses use no-store/nosniff headers and sanitized errors. Cross-mission
resource references return not found. Runtime wiring is opt-in and requires
both concrete recovery services together, using the exact same mission and
diagnosis dependencies; the configured evidence store must be the diagnosis
service's exact evidence store. These routes only diagnose and plan. They do
not invoke remediation, schedule workers, approve tasks, or accept missions.


## Mission recovery outcome intelligence

`automation/mission_recovery_outcomes.py` records an immutable before/after
observation for two evidence snapshots from the same owner and mission. It
recomputes the quality-gate projection for each snapshot and stores bounded
summaries: evidence completeness, finding and incomplete/failed counts,
independent-review count, review state, preserved dissent, and whether the
human acceptance gate remains outstanding.

The outcome categories are `observed_improvement`, `observed_regression`,
`no_observed_change`, and `insufficient_data`. A directional observation
requires complete evidence on both snapshots and a complete post-snapshot
independent-review gate. The result explicitly declares
`interpretation=observational_not_causal`; it never claims that the proposed
recovery caused the change. Specialist agreement is not truth, external
verification, or mission acceptance.

Records bind both immutable snapshot IDs and SHA-256 digests, optional
same-mission recovery plan ID, and a deterministic comparison summary. They
are owner-scoped, idempotent, integrity-checked, and protected by
application-level append-only SQLite triggers. Exact idempotent replay returns
the originally recorded observation even if later reviews are added to a
snapshot; a reused key with different source snapshots conflicts.

Authenticated routes are:
- `POST /v1/missions/{mission_id}/recovery-outcomes` with exactly
  `before_snapshot_id`, `after_snapshot_id`, and optional `plan_id`,
  plus `Idempotency-Key`.
- `GET /v1/missions/{mission_id}/recovery-outcomes/{outcome_id}`.

Runtime wiring is opt-in and requires the exact configured evidence and
quality-gate instances. Supplying a plan ID additionally requires a configured
planning store and verifies that the plan belongs to the same mission.
Outcome recording does not dispatch work, alter plans, update model weights,
change policy, approve tasks, or accept missions. Any future learning system
must consume these observations as non-causal signals and remain separately
evaluated and governed.


### Descriptive recovery learning report

The outcome store also exposes `learning_report(actor_id, mission_id)` and
`GET /v1/missions/{mission_id}/recovery-learning`. The report is owner-scoped,
bounded to the most recent 1,000 records, verifies each stored digest, and
summarizes observed outcome counts plus simple before/after unresolved-work
and independent-review-coverage deltas. A configurable minimum sample
(default 3, bounded 3–100) controls only the descriptive sample indicator.

This is a retrospective summary, not a predictive model, causal estimate,
specialist ranking, or validated strategy score. Small samples are explicitly
labelled insufficient. The report never updates policies, weights, permissions,
plans, or execution behavior. It exposes no task output, reviewer comments,
provider payloads, or exception text.


### Specialist activity analytics

`GET /v1/missions/{mission_id}/specialist-activity` provides a bounded,
owner-scoped participation summary from immutable evidence snapshots and
independent review records. It reports evidence contribution counts,
distinct snapshots contributed to, review submission counts, and structured
review dispositions. The report is not a quality score, performance rating,
or ranking; it does not infer correctness from agreement or disagreement.
It requires the same recovery-outcome read authorization and supports a
minimum-sample indicator. At most 1,000 snapshots are examined, with integrity
checks before aggregation. No automatic reviewer assignment, task routing,
policy update, or permission change occurs.


## Specialist execution reliability intelligence

The authenticated `GET /v1/missions/{mission_id}/specialist-execution` report
aggregates the canonical mission plan's specialist assignments with task states
read through the owner-authorized `TaskRuntime`. It reports assigned and
unlinked subtasks, completed/needs-work/running/pending subtasks, linked task
attempts, and succeeded/failed/cancelled/interrupted/active task-attempt counts.
The report is bounded by the mission's 200-subtask/task-link limit and requires
the caller to hold the mission recovery outcome read capability plus task-read
authorization for every linked task.

This is operational reliability telemetry, not a quality score. Retries count
as separate task attempts, so attempt counts must not be interpreted as
independent samples. The minimum-sample indicator is conservative and based
on terminal attempts; no success-rate ranking, confidence-weighted truth,
automatic reassignment, permission change, or policy update is performed.
Specialist activity and review dispositions remain a separate participation
report and are never used as execution-success signals. A missing or
unreadable authoritative task record fails the report rather than being
silently counted as success or failure.


## Specialist capability coverage

Mission subtask plans may optionally declare up to 32 unique
`required_capabilities` identifiers. These are explicit requirements supplied
by the trusted planner; the mission store preserves them in the canonical plan
digest and leaves legacy plans without the field unchanged.

The authenticated
`GET /v1/missions/{mission_id}/specialist-capability-coverage` report compares
those requirements with the assigned specialist's current enabled registry
declaration from `SpecialistAgentCoordinator`. It reports covered and missing
capability IDs, unavailable specialists, and an aggregate coverage ratio.
The caller needs mission recovery read authorization and the coordinator's
separate `agent:read` permission. The coordinator must be explicitly injected
when constructing `MissionRecoveryOutcomeStore`; otherwise the endpoint fails
closed as unavailable.

A registry declaration is not verified competence, evidence of past success,
or proof that a specialist can safely perform a task. Missing requirements are
not silently inferred from natural-language acceptance criteria. Tasks without
explicit capability requirements are labelled
`requirements_not_declared`. This report is descriptive only: it does not
route, enable, disable, reassign, or dispatch specialists and does not change
permissions or policy. Capability coverage must be interpreted alongside the
separate authoritative execution report and human-reviewed evidence.


## Capability preflight before task materialization

When a mission plan explicitly declares `required_capabilities`, the
`MissionExecutionCoordinator` requires an injected
`SpecialistAgentCoordinator` registry. Immediately before each task
materialization it refreshes the registry under the caller's `agent:read`
authorization and checks that the assigned specialist is enabled and declares
every required capability.

If the specialist is unavailable or a requirement is missing, the subtask is
reported in `skipped` and no workflow task is created or linked. If the
registry is absent, unreadable, or unauthorized, preparation fails closed.
Plans without explicit capability requirements retain their prior behavior.

This is a preparation-time metadata gate, not a proof of skill, execution
authorization, or a substitute for the independent task policy check. The
registry can change after the read; deployments requiring stronger
concurrency guarantees should serialize registry changes with mission
preparation or introduce a versioned registry snapshot contract. No automatic
rerouting, reassignment, approval, or execution occurs.


## Versioned specialist capability snapshots

The specialist registry maintains a monotonic revision in
`specialist_registry_revision`. Initial registrations, runtime registration,
and enable/disable changes advance the revision in the same SQLite transaction
as the registry mutation. No-op enable/disable requests do not advance it.

`SpecialistAgentCoordinator.capability_snapshot(actor_id=...)` returns a
revision and sanitized declarations from one consistent SQLite read
transaction. Mission task preparation compares the assigned specialist against
that snapshot, resolves the trusted task definition, and re-reads the registry
revision immediately before enqueue. If the revision changed during
preparation, it skips task creation and reports
`specialist_registry_changed_during_preparation`. Prepared task responses
include the validated registry revision.

The snapshot and revision reads both require the coordinator's `agent:read`
authorization. Preparation independently checks mission coordination
authorization and task policy. This is an optimistic concurrency guard, not a
cross-database atomic transaction: a registry mutation can still occur in the
small interval between the final revision read and task enqueue/link. The
report therefore identifies the version used for validation but must not be
interpreted as a distributed lock or immutable authorization grant. Deployments
requiring strict serialization must place registry and workflow writes behind
one transactional store or provide a shared lease/transaction coordinator.

## Capability requirements in executable task contracts

When a canonical mission subtask declares `required_capabilities`, successful
registry routing is not sufficient to materialize a task. The trusted task
definition must also name a registered `AgentExecutionSpec`. The coordinator
resolves that spec through the runtime's operator-owned
`execution_spec_resolver` and requires every mission capability to be present
in the spec's immutable `capabilities` tuple. Missing, malformed, or
insufficient trusted specs fail closed before enqueue.

The task runtime persists the execution spec identity and canonical SHA-256
digest. The gate-first worker resolves the same trusted spec after claim and
checks its digest before sandbox execution. This carries the declared
capability contract across the preparation/claim boundary; the mission's
registry declaration remains metadata, not proof of competence or a grant of
runtime permissions. Actual tool and resource authorization remains enforced
by the execution environment and its trusted policy adapters.



### Capability-constrained execution boundary

Mission task preparation validates explicit capability requirements against the enabled specialist registry and the trusted execution specification. The registry revision is rechecked immediately before task enqueue; this is an optimistic concurrency guard, not a transaction spanning registry mutation and workflow task creation. A residual time-of-check/time-of-use window remains.

The legacy `MissionSpecialistWorker` is text-only and is not a gate-first executable worker. It now refuses to claim mission subtasks that declare `required_capabilities`, even when the task is otherwise linked and approved. Such tasks are eligible only for the bounded `MissionGateFirstWorkerSupervisor` path documented below, where the gate-first worker independently validates mission assignment, the current capability contract, and the trusted execution-spec digest at claim time. No automatic fallback or approval is performed.

## Bounded gate-first mission execution

`MissionGateFirstWorkerSupervisor` composes already-linked executable
mission tasks with operator-configured `GateFirstCodingWorker` instances and
the durable `MissionExecutionReconciler`. It is a finite, explicit
host-invoked cycle, not a scheduler or daemon.

Before considering a task, the supervisor checks the canonical subtask state,
dependency completion, exact assigned specialist, owner-matched workflow task,
and executable-spec identity. The gate-first worker then performs the atomic
mission-aware claim, trusted spec/digest and capability checks, lease-fenced
sandbox lifecycle, and evidence handoff. After success, the supervisor asks
the reconciler to reread durable workflow evidence and advance the exact
mission link. A later cycle can recover the crash window without rerunning the
task.

The supervisor consumes only tasks already materialized and linked by the
mission coordinator. It does not create tasks, approve work, retry failed
attempts, reassign specialists, or accept missions. Missing workers, failed
preflight, stale assignments, and unavailable evidence remain pending or
rejected for host/operator review. The host must supply trusted authorization,
worker identities, spec/profile resolvers, evidence persistence and recovery
adapters. No authenticated API route or deployed background scheduler is
implied by this integration primitive.

## Trusted host composition

`automation.gate_first_mission_composition.build_gate_first_mission_supervisor`
is the host composition entry point for gate-first mission execution. The
application supplies the canonical `MissionStore`, specialist-to-worker
mapping, shared `ExecutionEvidenceStager`, and trusted authorization
callbacks. The factory verifies that all workers share the exact `TaskRuntime`,
the mission and task stores resolve to the same database path, each worker has
a unique actor identity, and all workers use the same evidence stager.

For each configured specialist, the factory constructs an
`ExecutionEvidenceRecovery` adapter using that worker's actor and trusted
evidence persister. The reconciler resolves actors only from the fixed
specialist mapping and invokes recovery only for the resolved worker actor.
The supervisor then remains a finite host-invoked cycle. The factory does not
derive tenant ownership from an HTTP payload, start background work, or expose
an authenticated endpoint; an application must separately compose its
authenticated principal-to-owner policy and any managed scheduler.

### Cooperative cancellation for gate-first mission cycles

The gate-first mission supervisor accepts an optional host-owned
`should_stop` callback. It is checked immediately before each new task claim;
a literal `True` stops the cycle without claiming another task. A callback
exception or any non-boolean result also stops further claims
(`stop_check_unavailable` or `invalid_stop_signal`). The callback is not
serialized from mission/task input and is not passed into the sandbox as an
authority source. A stop request does not revoke or forcibly terminate a task
already claimed; active-task cancellation remains governed by the worker's
lease guard and sandbox lifecycle. Reconciliation of already-completed work
still runs before new claims so durable successes are not lost.

## Durable mission execution cycle ledger

`automation.mission_cycle_ledger.MissionCycleLedger` records explicit host
invocations of mission supervision in the same SQLite database as the
workflow store. A cycle has a unique ID, owner and mission scope, an
idempotency key, a bounded task budget, start/heartbeat/finish timestamps,
a version, a terminal outcome, and a bounded sanitized report.

The host starts a cycle with `mission:cycle:start`, periodically records
progress with `mission:cycle:write`, and records a terminal report with the
same write permission. Read access requires `mission:cycle:read`.
Stale-cycle recovery requires `mission:cycle:recover` and an explicit
offset-aware cutoff. Recovery marks old running cycle records
`interrupted`; it does not restart the supervisor, reclaim tasks, or replay
side effects. Cycle start idempotency is scoped to owner, mission and key.
Terminal completion is idempotent only for an exact same terminal state,
report and error code.

Cycle records are operational lifecycle metadata, not a source of truth for
mission/task state. The ledger does not itself invoke a worker, start a
scheduler, terminate an active sandbox, grant approval, retry a task, or
accept a mission. The authenticated host must resolve owner identity and
decide when to invoke supervision. A cycle marked interrupted may have
completed some tasks before the host stopped; inspect canonical workflow
state and durable evidence before any further operator action.

### MissionCycleRunner and single-invocation claims

`automation.mission_cycle_runner.MissionCycleRunner` wraps the concrete
gate-first mission supervisor with the durable cycle ledger. It starts or
idempotently looks up the owner/mission-scoped cycle, then atomically acquires
a one-time execution claim before invoking the supervisor. A duplicate host
invocation using the same idempotency key cannot execute the same cycle a
second time. The claim is durable and is not released after a process crash;
stale-cycle recovery marks the record interrupted rather than risking replay.

The runner records `completed` or `stopped` from the supervisor report. If
supervision raises, it records a stable `supervisor_execution_failed` code
and a minimal report, then re-raises the original exception to the host.
Exception text is deliberately not persisted. The runner requires the ledger
and supervisor to share the same workflow database.

This is a synchronous host-invoked adapter, not a scheduler or daemon.
Heartbeats remain an explicit host responsibility for long-running invocations;
the runner does not spawn background threads. A process crash after the
execution claim leaves a running record that an authorized operator can later
mark interrupted. No task is automatically reclaimed or retried.

### Authenticated mission cycle lifecycle API

When explicitly configured in `build_conversation_runtime`, the
`AuthenticatedMissionCycleAPI` exposes:

- `POST /v1/missions/{mission_id}/cycles` — create or idempotently retrieve a
  cycle record using an `Idempotency-Key` header and bounded `max_tasks`.
- `GET /v1/missions/{mission_id}/cycles/{cycle_id}` — read the owner-scoped
  record.
- `POST /v1/missions/{mission_id}/cycles/recover` — mark bounded stale
  records interrupted using an offset-aware `heartbeat_before` cutoff.

The API derives the session user from bearer authentication, then requires a
trusted host-supplied `mission_cycle_owner_resolver(user, mission_id)` to map
that identity to the canonical mission owner. It never accepts owner IDs from
request payloads. The ledger performs action-specific authorization for
start, read, and recovery. Runtime composition requires the ledger database
to be the authentication database.

This API does not invoke the cycle runner, claim execution, dispatch tasks,
resume interrupted work, or expose callback configuration. Recovery returns
`resumed: 0` by design.

### Mission cycle dashboard and history

The authenticated mission-cycle API also exposes read-only dashboard views:

- `GET /v1/missions/{mission_id}/cycles?limit=25` returns a bounded page of
  owner-scoped cycle records. `limit` is 1–100. Subsequent pages use the
  `before_started_at` and `before_cycle_id` values from `next_cursor`.
- `GET /v1/missions/{mission_id}/cycles/summary` returns total cycles,
  counts by lifecycle status, running/terminal totals, and the latest cycle
  timestamp/status.

Both endpoints require `mission:cycle:read`. The summary is calculated from
durable lifecycle metadata and does not score specialist quality, infer task
correctness, or imply mission acceptance. History is paginated rather than
loading an unbounded collection. Dashboard access is read-only; it cannot
claim, start, stop, retry, or recover execution.

### Mission cycle event history and health signals

Cycle lifecycle transitions are also written to the append-only
`mission_execution_cycle_events` table in the same SQLite transaction as the
corresponding cycle mutation. Events include cycle start, execution claim,
heartbeat, finish, and stale interruption. SQLite triggers reject update and
delete operations on event rows. Event details are deliberately compact and
exclude worker output, credentials, and exception text.

`GET /v1/missions/{mission_id}/cycles/{cycle_id}/events` returns an
owner-authorized, bounded page (1–100) in reverse event order, with
`before_event_id` pagination.

The cycle summary includes a stale-running count using a 300-second default
heartbeat-age threshold, the oldest running heartbeat age, and up to 20
aggregated machine-readable failure codes. These are operational signals,
not automatic alerts or diagnoses. No scheduler, notification delivery,
recovery, or replay is activated by these metrics.

### Mission cycle alerting and acknowledgement

Mission cycle alert evaluation is an explicit authenticated operation:
`POST /v1/missions/{mission_id}/cycles/alerts/evaluate`. The evaluator checks
stale heartbeats, repeated failed cycles in a rolling 24-hour window, and
prolonged running cycles. Thresholds are bounded and may be supplied by the
caller; defaults are 300 seconds, three failures, and 1,800 seconds.

Alerts are durable and deduplicated per owner, mission, and alert type while
active or acknowledged. Operators can list alerts with
`GET /v1/missions/{mission_id}/cycles/alerts`, acknowledge them with
`POST /v1/missions/{mission_id}/cycles/alerts/{alert_id}/ack`, and inspect
append-only alert history through `GET /v1/missions/{mission_id}/cycles/alert-events`.
Evaluation resolves an alert when its condition clears. Acknowledgement does
not resolve an alert, and resolved alerts cannot be acknowledged.

Alert evaluation never interrupts, restarts, retries, or dispatches cycle work.
It is not scheduled automatically. Delivery notifications are not part of
this milestone; alert state and event history remain available through the
authenticated API.


### Mission-cycle alert notification outbox

`MissionCycleNotificationOutbox` provides a durable, owner-scoped outbox for persisted mission-cycle alert transitions. A trusted host supplies destination resolution and delivery callbacks; destinations are represented only by opaque IDs and channels, never by tenant-supplied URLs or credentials. Enqueue validates each event against the immutable `mission_cycle_alert_events` ledger and deduplicates by owner, mission, event, and destination. Payloads contain only alert identity/type, transition, observed value, threshold, and event timestamp; cycle reports and exception text are excluded.

Dispatch is an explicit bounded call. Claims use expiring leases and fencing tokens, retries use bounded exponential backoff, and exhausted deliveries become dead-letter records. The stable downstream idempotency key is event ID plus destination ID. External delivery is at-least-once: a receiver must honor that key to suppress duplicates. The host must ensure destination consent/verification and secure transport; this module does not validate or fetch destination URLs. No scheduler, automatic notification dispatch, or exactly-once guarantee is provided. Delivery history is owner-authorized and omits payloads and secrets.


### Authenticated notification API

When the host configures `mission_cycle_notification_outbox` alongside the mission-cycle ledger in `build_conversation_runtime`, the authenticated mission-cycle API exposes:

- `POST /v1/missions/{mission_id}/cycles/alerts/notifications/enqueue` with `{"event_ids":[...]}` to enqueue persisted alert transitions for the host's currently trusted destinations.
- `GET /v1/missions/{mission_id}/cycles/alerts/notifications?limit=...` to read bounded owner-scoped delivery metadata.
- `POST /v1/missions/{mission_id}/cycles/alerts/notifications/dispatch` with optional `{"limit":N}` to explicitly invoke bounded delivery.

The API resolves owner identity from the authenticated session and the trusted host resolver. The outbox independently enforces mission read/write authorization. If no outbox is configured, these routes fail closed with a service-unavailable response. Enqueue is separate from alert evaluation and acknowledgement; the host may explicitly enqueue the resulting event IDs. Dispatch is never triggered by a read or enqueue request.


Alert transitions can now enqueue notification intents transactionally. Before alert evaluation or acknowledgement, the authenticated API refreshes the mission's trusted destination IDs/channels through the host resolver. An SQLite trigger on the immutable alert-event ledger inserts one pending outbox row per enabled destination in the same transaction as the alert event. A failed alert transaction therefore cannot leave a notification intent without its corresponding event, or vice versa. Destination refresh is a separate preflight transaction; it does not dispatch messages. The explicit dispatch endpoint remains the only delivery path.


Notification destination refresh also revokes removed destinations: pending, retrying, and leased outbox rows for removed destinations are marked cancelled, and dispatch only claims rows whose destination is currently enabled. Dispatch rechecks destination enablement immediately before invoking the host delivery callback. Revocation cannot recall an external request already in flight; hosts should make delivery callbacks bounded and use the stable idempotency key for downstream deduplication. Cancelled rows are retained for audit and are not automatically replayed if a destination is later re-enabled.
