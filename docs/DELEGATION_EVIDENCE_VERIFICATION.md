# Delegated task evidence verification

Yuki must not equate a specialist worker's `succeeded` task state with proof that
the user's goal was achieved. The delegation loop therefore reports
`all_tasks_succeeded_unverified` until a separate verifier has evaluated
acceptance criteria.

## Current integrity verifier

`automation.delegation_verifier.DelegationEvidenceVerifier` is a bounded,
deterministic verifier for exact artifact identity. A trusted planner/owner
supplies one to twenty criteria, each containing a stable criterion ID, an
approved evidence reference, an expected SHA-256 digest, and (for semantic
review) a bounded owner-approved acceptance statement. Legacy criteria may
omit the statement for deterministic integrity verification, but cannot enter
independent semantic review until the owner updates and approves the contract. A trusted injected
resolver retrieves bytes for that reference; the verifier computes the digest
and returns `verified`, `failed`, or `inconclusive`.

- A report is verified only if every criterion has an exact digest match.
- A mismatch is failed.
- Missing, invalid, oversized or unavailable evidence is inconclusive.
- No model is asked to certify its own output.
- The verifier itself performs no filesystem, network, shell, model or tool
  access; the injected resolver is a separate trusted boundary.
- Criteria must come from a trusted acceptance contract, not from the specialist
  whose work is being checked.

**Important limitation:** a digest match proves that retrieved bytes match the
predeclared artifact digest. It does not prove that the artifact is correct,
safe, complete, or semantically satisfies a broad natural-language goal.
Successful execution without acceptance criteria remains explicitly unverified.

## Current integration boundary

Typed acceptance criteria are persisted with each plan subtask. The coordinator
runs the deterministic verifier only after TaskRuntime reports execution
success, and only resolves evidence references already recorded in that task's
artifact event journal. Reports are persisted in SQLite, restored with the
plan, and retained in append-only, digest-deduplicated history. A later retry
does not erase earlier failed or inconclusive reports.

Dependent work with declared acceptance criteria is dispatched only after the
dependency's report is verified. Failed evidence blocks dependents; unavailable
or inconclusive evidence keeps them waiting. Approval-required tasks are never
approved by the delegation loop.

The authenticated cockpit exposes owner-scoped plan listing and plan detail.
The list endpoint returns at most 25 of the owner's newest plans; the
coordinator also supports a bounded limit up to 50. These endpoints are
read-only and do not approve, dispatch, retry, or mutate work.

## Independent semantic-review acceptance statements

`EvidenceCriterion.acceptance_statement` is optional for backwards-compatible
plan reads and deterministic digest verification, but independent review
proposal creation requires every criterion to carry a non-empty statement of
at most 1,000 characters. Control characters other than newline and tab are
rejected. The statement is included in the plan's canonical intent and the
independent-review manifest digest, rechecked during approval and task
materialization, and delivered with the exact criterion in the trusted reviewer
context. The decision ledger requires each assessment to repeat the exact
approved statement; a changed or missing statement is rejected. Legacy plans
remain readable but are not eligible for semantic review until updated through
the owner-approved plan workflow.

These statements are acceptance data, not executable instructions. Reviewer
models must treat them as the criterion being evaluated and must still treat
evidence content as untrusted data.

## Remaining verification limits

The current verifier proves exact artifact identity/integrity, not semantic
correctness. A production host must inject a trusted resolver that enforces
its own bounded reads and access controls. The resolver is not derived from
model output. Mission listing and detail are monitoring surfaces; conversational
mission proposal, explicit plan review, approval, and controlled execution
remain separate capabilities and must not be conflated.
 
## Durable plan ownership

Specialist plans are bound to the actor that created them. Read, dispatch, cancellation, and idempotent replay all verify the persisted owner in addition to the host authorization callback. Legacy rows created before owner metadata existed are marked unowned and fail closed; the migration does not guess an owner from task names or ambient runtime state.

## Trusted plan acceptance criteria

Each durable specialist subtask may now carry up to twenty typed exact-artifact criteria. Criteria are validated before persistence, included in the canonical idempotency digest, stored in SQLite, and restored on plan reads/restarts. Changing or removing a criterion while reusing an idempotency key is therefore a payload conflict. Older rows migrate to an empty criteria list and remain explicitly unverified. This schema change does not yet execute verification or claim semantic goal completion; the independent evidence resolver and report persistence are still integration work.

## Idempotency under registry changes

An idempotent replay compares the submitted task intent and trusted acceptance contract with the persisted plan before consulting the current specialist registry. It returns the original agent assignment even if that specialist has since been disabled. A changed request under the same idempotency key remains a conflict. New plans still route against the current enabled registry.

## Coordinator verification lifecycle

The coordinator accepts an optional trusted evidence resolver. After (and only after) TaskRuntime reports a subtask as succeeded, the coordinator reads that task's authorized event journal and builds an allow-list from its `task.artifact` references. The resolver is invoked only for acceptance-criterion references present in that allow-list. The resulting deterministic digest report is persisted in a separate SQLite table and restored with the plan. Missing resolver configuration produces an inconclusive report; an unjournaled reference never reaches the resolver. A task can therefore be execution-succeeded while its acceptance verification is failed or inconclusive. Digest matches prove exact artifact identity only, not semantic correctness.

A downstream subtask cannot dispatch when a dependency has declared acceptance criteria until that dependency's report is `verified`. A failed upstream contract blocks dependents; an inconclusive contract keeps them waiting so an operator can resolve the evidence source and retry verification. A plain TaskRuntime `succeeded` state is not sufficient to unlock dependent work when acceptance criteria exist.

## Authenticated cockpit read API

When the host injects a configured specialist coordinator, authenticated owners can retrieve a plan through `GET /v1/agent-plans/{plan_id}`. The API derives the actor from the authenticated session and delegates owner plus `agent:read` enforcement to the coordinator. The response contains the plan's specialist assignments, task states, acceptance criteria, and persisted verification report. An unconfigured host returns a service-unavailable response; cross-owner or policy-denied access returns forbidden; unknown plans return not found. The endpoint is read-only and does not approve, dispatch, retry, or otherwise mutate work.


## Append-only verification history

Every distinct verification report is retained in an append-only SQLite history table,
bound to its plan and subtask and deduplicated by a SHA-256 digest of the canonical
report. The latest report remains available for dependency gating, while the full
ordered history is returned with the plan for operator review. Rechecking an
inconclusive or failed artifact after the evidence source is repaired therefore
does not erase the earlier result. Identical repeated reports do not create
duplicate history entries.


## Non-executable mission proposals

`automation.mission_proposals.MissionProposalStore` stores authenticated,
owner-scoped mission proposals separately from executable specialist plans.
The API accepts a bounded objective, summary, and up to twenty typed subtasks.
It validates identifiers, required capabilities/permissions, dependency
references and acyclic dependency ordering using the coordinator's plan
validator. Proposal creation does not consult the agent registry, route a
specialist, create a TaskRuntime task, or dispatch work.

Untrusted mission drafts pass through `automation/mission_intelligence.py`
before registry routing. The parser enforces an exact schema, bounded text and
collections, valid task identifiers and dependency graph, and rejects unknown
fields such as caller-supplied owners or task IDs. It forcibly marks every
subtask as approval-required even if a model proposes a lower setting. This is
The provider-backed `generate_mission_draft` adapter now asks the configured
text provider for strict JSON with no tools exposed, parses the result through
this same boundary, and replaces every model-supplied permission set using an
injected host-owned permission policy. Provider output is capped; malformed
JSON and invalid policy output fail closed. This adapter is currently a library
boundary: it is not yet wired to the chat/API or cockpit, does not persist
proposals, and does not establish which host permission policy should be used.

Before persistence, the authenticated proposal API asks the coordinator for
a read-only routing preview. The coordinator refreshes its specialist registry
from SQLite and verifies that every requested capability and permission can
be satisfied by an enabled specialist. This check creates no plan or workflow
task and dispatches nothing. The preview is deliberately not an approval or
a durable assignment; the live registry and owner policy must be checked again
when a future approval operation is implemented.

The JARVIS cockpit now exposes a mission objective form, renders the
proposed subtask DAG and live specialist assignment preview using text-only DOM
updates, and lets the owner explicitly save that draft as a pending-review
proposal. Saving reuses the existing owner-scoped proposal API and does not
approve or execute it. Provider failures return an opaque unavailable response;
the browser does not receive provider exception details.

The authenticated `POST /v1/mission-drafts` endpoint now invokes an injected
provider-backed draft generator and performs a second strict validation at the
API boundary. It then asks the live coordinator for a read-only assignment
preview and returns the proposed draft plus assignments for user review. The
endpoint does not persist a proposal or create a workflow task. The original
authenticated request objective remains authoritative; model output cannot
rewrite the user's goal. The embedding runtime must explicitly inject the
generator (including its host-owned permission policy); otherwise the endpoint
returns planner-unavailable.

Proposals are persisted as `pending_review` and can be listed only by
their authenticated owner. Idempotency keys are unique per owner; an identical
replay returns the original proposal and a changed payload conflicts. The API
rejects unknown JSON fields, including caller-supplied task IDs. Model-generated
acceptance evidence is not accepted through this boundary; trusted evidence
contracts must be attached through a separate owner-controlled path.

Each proposal exposes its SHA-256 content digest as a review fingerprint.
The authenticated owner can retrieve one proposal through
`GET /v1/mission-proposals/{proposal_id}`; the detail lookup is owner-scoped
and returns the same immutable digest stored with the canonical objective,
summary and normalized subtask graph. The cockpit displays a short fingerprint
for visual confirmation. The authenticated owner can now approve a proposal through
`POST /v1/mission-proposals/{proposal_id}/approve`. The request requires
an explicit confirmation flag and the full SHA-256 digest. The store performs
an owner-scoped compare-and-set under a SQLite write transaction and records
the approver, timestamp, digest and deterministic plan-materialization
idempotency key. Replays for the same digest are idempotent; stale digests,
other owners and missing approval permission fail closed. Approval produces
`approved_pending_plan` only. A trusted worker can retrieve the durable
approval intent by owner and proposal ID to recover after a restart.

The API refreshes and checks live specialist routing before recording approval.
That preview is not a cross-database transaction with the proposal store, so
plan materialization must repeat owner authorization, policy and specialist
registry validation immediately before creating the plan. The coordinator
must receive the persisted idempotency key, and retries must reuse it. This
approval endpoint does not create a plan, workflow task or dispatch; each
subtask remains approval-required for its own action boundary. A separate
explicit execution action remains distinct from mission approval.


## Approved mission plan materialization

The trusted `MissionMaterializer` converts an approved proposal into a durable
specialist plan, but does not advance that plan or dispatch work. Every call
revalidates the authenticated owner through a dedicated `mission:materialize`
policy, reloads the owner-scoped proposal and approval intent, compares the
full approved digest, and refreshes the current specialist registry and
capability/permission routing.

The materializer uses only the idempotency key persisted in the approval
record. The coordinator independently authorizes `agent:plan` and creates
the plan transactionally. A second transaction records the resulting plan ID
in the approval store. These databases do not share a distributed transaction:
if the process stops after plan creation but before recording the plan ID, a
retry revalidates the proposal and registry, then the coordinator's idempotent
submit returns the already-created plan. The approval store then records its
ID. A different plan ID for the same approval is rejected.

All materialized subtasks are forced to `requires_approval=True`, even if a
proposal attempted to lower that setting. This mission-level approval only
authorizes durable plan creation; it does not authorize task actions, create
workflow tasks, advance the plan, or run specialist workers. An independent
task approval and a separate execution request are still required. The authenticated
`POST /v1/mission-proposals/{proposal_id}/materialize` endpoint now exposes
this operation only when the host explicitly injects a configured
`MissionMaterializer`. The request requires the full digest and an explicit
confirmation flag; the API returns the durable plan and explicitly reports
that nothing was dispatched. Runtime injection is optional and disabled by
default. No run endpoint or background recovery scheduler is enabled.


## Owner-scoped plan cancellation

The authenticated
`POST /v1/agent-plans/{plan_id}/cancel` endpoint requires an exact
`{"confirm": true}` body and the coordinator's dedicated `agent:cancel`
authorization. It delegates cancellation to `SpecialistAgentCoordinator`,
which owner-checks the plan, cancels pending subtasks without creating runtime
tasks, and cancels already-enqueued tasks through TaskRuntime's versioned,
audited cancellation transition. A concurrent completion is reconciled from
the authoritative task record rather than overwritten. Cancellation does not
start or dispatch work. The endpoint returns the resulting plan state so the
cockpit can show partial completion alongside cancelled work.


## Explicit delegation execution

The authenticated
`POST /v1/agent-plans/{plan_id}/execute` endpoint is opt-in and requires the
exact body `{"confirm": true}`. The host must inject a configured
`DelegationLoop`; otherwise the endpoint returns unavailable. The loop
reuses the existing coordinator and bounded worker, with coordinator
authorization for dispatch and plan ownership checks. Its iteration, worker,
and task limits retain the loop's conservative defaults.

Mission materialization deliberately marks every subtask as approval-required.
Consequently, an execution request can materialize dependency-ready runtime
tasks, but the loop stops at the approval boundary and does not invoke the
worker until those tasks are separately approved. The API reports
`awaiting_approval` distinctly and always labels the result as not yet
verified; a worker's success is not represented as mission completion.
Cancellation remains available through the separate explicit cancel endpoint.


## Version-bound specialist task approval

The authenticated
`POST /v1/agent-plans/{plan_id}/subtasks/{subtask_id}/approve` endpoint
requires exactly `{"confirm": true, "expected_version": N}`. The API resolves
the subtask through the owner-scoped plan, verifies that a runtime task exists
and its definition explicitly requires approval, then delegates to
TaskRuntime's `task:approve` authorization and atomic version check.

Approval is bound to the current authenticated session (only a hash of the
session identifier is persisted by the workflow store). Stale versions and
concurrent state changes return a conflict; the client must reload the task
before retrying. Approval records an audit event but does not itself invoke a
worker. A separately configured bounded delegation loop or worker may consume
the approved task under its own authorization and lease checks. Session
revocation can cancel queued work approved by that session.


## Mission recovery and reconciliation

Worker lease recovery and mission reconciliation are separate operations.
Expired worker leases are journaled as `interrupted`; the runtime does not
automatically replay those side effects. An operator may explicitly request a
fresh retry through TaskRuntime, which creates a distinct idempotent task and
requires approval again when the original definition required approval.

The authenticated
`POST /v1/agent-plans/{plan_id}/reconcile` endpoint requires
`{"confirm": true}`. It reads the owner's durable task records and refreshes
non-terminal mission subtask projections. It does not enqueue tasks, claim
leases, invoke workers, or retry interrupted work. Interrupted task records
are reflected as failed mission subtasks while the underlying task remains
`interrupted` with its lease-expiry audit event.

Use reconciliation after service restart or when the cockpit's mission view
may be stale. Use the separate explicit execution and retry controls only after
reviewing the authoritative task state and approval requirements.


## Explicit specialist task retry

A failed mission subtask can be retried through
`POST /v1/agent-plans/{plan_id}/subtasks/{subtask_id}/retry` with the exact
body `{"confirm": true, "expected_version": N}`. The caller needs plan dispatch
permission, task retry permission, and task cancellation permission (so a
replacement that loses its attach race can be safely cancelled). The original
task must still be failed
or interrupted at the supplied version.

Retry creates a distinct task with an idempotency key derived from the original
task ID and observed version. The new task is attached to the existing mission
only if the subtask still references the original failed task. A concurrent
mission change prevents attachment and the new task is cancelled when it is
still safely cancellable.

Approval-required definitions return to the approval-waiting state: the prior
session approval is not copied. The retry endpoint never dispatches a worker.
Successful and cancelled tasks are not retryable; stale versions return a
conflict so the operator must reload the task before deciding again.


## Read-only mission timeline

The owner-authenticated
`GET /v1/agent-plans/{plan_id}/timeline` endpoint and cockpit
`/timeline PLAN_ID` command expose a bounded, redacted view of the task event
journal across the mission's attached subtasks. The timeline includes event
kind, timestamp, task/subtask identifiers and sequence; it follows the
journal's validated `retry_of` relationship so earlier attempts remain
visible after a retry replaces the current task attachment.

The projection deliberately omits event payloads, actor identifiers, task
definitions, prompts, progress messages, artifacts and task results. Each
underlying task read still passes TaskRuntime's task-read authorization, in
addition to plan ownership and agent-read authorization. The endpoint is
read-only, returns at most 100 events, and never dispatches, retries or
reconciles work. It is an operational history view, not a substitute for
authoritative task state or acceptance-evidence verification.


## JARVIS executive mission overview

The owner-authenticated `GET /v1/agent-plans/overview` endpoint and cockpit
`/overview` command aggregate up to 25 recent owner-scoped plans. The response
contains per-plan state counts and a bounded attention list with fixed reason
codes, recommended-action identifiers, task versions, and dependency blockers.
It intentionally omits mission descriptions, task prompts, results, event
payloads, and raw errors.

The overview uses the same read-only diagnosis projection as the individual
mission diagnostics endpoint. It does not dispatch, approve, retry, reconcile,
cancel, or mutate any task. Actions remain separate and permission-bound.

## Read-only mission diagnosis

The owner-authenticated `GET /v1/agent-plans/{plan_id}/diagnostics`
endpoint and cockpit `/diagnose PLAN_ID` command provide a current,
read-only operational explanation for each subtask. Reason codes distinguish
approval-required work, queued and running tasks, incomplete or failed
dependencies, unavailable specialists, interrupted/failed tasks, and
acceptance-evidence verification.

The diagnosis reads current TaskRuntime records for attached tasks and applies
the plan's dependency and evidence contracts. It returns fixed reason codes,
recommended-action identifiers, subtask/task identifiers, task version, and
status counts. It does not expose task descriptions, prompts, workflow
definitions, event payloads, results, or error details.

Recommendations are advisory only. The endpoint and cockpit command never
approve, dispatch, retry, reconcile, cancel, or otherwise mutate a task. Any
suggested approval or retry must still use the existing explicit, version-bound
user action.


## JARVIS specialist operations

The authenticated `GET /v1/specialists/operations` endpoint and cockpit
`/specialists` command expose the registered specialist IDs, display names,
enabled state, and capability labels. Workload counts are derived only from
the authenticated owner's most recent bounded set of durable mission plans.
They are not global worker metrics and must not be interpreted as total
platform-wide utilization or performance. This avoids enumerating workflow
tasks whose records do not independently carry an owner identity.

The response is read-only. It does not expose specialist permissions,
instructions, task descriptions, results, or event payloads, and it does not
dispatch or mutate tasks. Workload is currently an owner-scoped mission
snapshot; latency, quality, reliability, and cross-owner capacity metrics
require a separately designed privacy-safe telemetry model.


## Specialist outcome signals

The specialist operations report includes bounded outcome aggregates from the
authenticated owner's recent mission plans. Completion success rate is
successful subtasks divided by successful plus failed subtasks; cancelled and
blocked work is excluded from that denominator. Evidence verification rate is
verified subtasks divided by all subtasks with a terminal verification result
(verified, failed, or inconclusive). Rates are `null` when there is no eligible
sample. Each metric includes its sample size or scope.

These are historical, owner-scoped signals, not a global agent leaderboard,
causal quality score, latency measure, or guarantee of future performance.
They do not yet change assignment decisions, specialist permissions, skills,
or model weights. Any future adaptive routing must define minimum sample
thresholds, avoid penalizing specialists for task difficulty or owner-specific
mix, and remain reviewable before affecting execution.


## Adaptive specialist recommendations

The read-only coordinator method `recommend_specialists` and authenticated
`POST /v1/specialists/recommendations` endpoint rank eligible specialists for
each proposed subtask. Eligibility is always gated first by the current enabled
registry, required capabilities, and required permissions. Historical outcomes
are considered only when both the completion sample and verification sample
meet the configured minimum (default five). Otherwise, ranking falls back to
lower active workload, tighter capability fit, and stable specialist ID order.

The endpoint accepts a strict mission-draft schema and returns at most five
candidate summaries per subtask, the recommended specialist, sample sizes,
and an explanation. It does not persist a plan, change an assignment, approve
anything, or dispatch work. The caller must present the recommendation for
human review; plan creation and approval must independently revalidate current
policy. Historical owner-specific outcomes are a weak signal and must not be
treated as a universal quality ranking or an automatic routing entitlement.


## Independent reviewer planning

Authenticated owners can preview independent reviewers for succeeded mission subtasks
through `GET /v1/agent-plans/{plan_id}/reviewers`. The coordinator only considers
enabled specialists advertising a `review` or `verification` capability and
always excludes the original executor. Candidate ordering uses owner-scoped
workload and only sufficiently sampled historical verification outcomes.

This is a planning preview, not a second execution path. It creates no review
task, does not expose the work description or artifact contents, and does not
change the plan's verification status. A future review-execution workflow must
create an explicitly approved, separately auditable task and independently
validate reviewer permissions and evidence access.


## Digest-bound independent review proposals

`automation.independent_review_store.IndependentReviewProposalStore` adds a
separate, owner-scoped approval record for a second specialist to review a
completed subtask. The proposal binds the plan/subtask, original executor,
distinct reviewer ID, and a sorted allow-list of stable evidence references
into a canonical SHA-256 manifest. Evidence bytes and task descriptions are
not copied into this record.

Proposal creation is idempotent for the same owner, subtask, reviewer, and
evidence manifest. Approval or rejection requires the full manifest digest and
the observed proposal version; stale versions and changed evidence scopes
conflict. Approval records the owner and timestamp and advances the version
to `approved_pending_task`.

This is intentionally a proposal/approval boundary only. It does not create a
TaskRuntime task, dispatch a reviewer, fetch evidence, grant reviewer
permissions, or update the mission's existing deterministic verification
status. A later task-creation operation must revalidate that the reviewer is
still enabled and has review capability, confirm the executor/reviewer
separation, independently authorize every evidence reference, and require a
separate execution boundary. Semantic review outcomes must remain distinct
from exact-digest integrity checks.


## Live-state review proposal coordination

`automation.independent_review_coordinator.IndependentReviewCoordinator`
connects the proposal store to the existing mission coordinator. Proposal
creation requires an owner-readable mission subtask whose coordinator status is
succeeded, an attached task whose authoritative TaskRuntime state is also
succeeded, at least one declared acceptance-evidence reference, and a reviewer
from the existing enabled review/verification candidate list. The executor
cannot review its own subtask.

Approval repeats the owner-scoped mission lookup, authoritative task-state
check, executor comparison, evidence-reference comparison, and live reviewer
registry validation immediately before the digest/version-bound store
transition. Disabling or removing the reviewer after proposal creation blocks
approval and leaves the proposal pending.

This adapter still stops at `approved_pending_task`. It does not create or
dispatch a review task. Evidence-reference resolution and authorization remain
a separate trusted boundary; a later materializer must not pass arbitrary
reference strings to a worker as if they were authorized evidence.


## Complete evidence-contract binding

Independent-review proposal manifests include each acceptance criterion's
identifier, stable evidence reference, expected SHA-256 digest, and owner-approved
acceptance statement. The canonical
proposal digest therefore changes if a criterion is renamed, points to a
different artifact, or changes its expected content hash. Approval reloads the
mission and compares the complete criterion tuples before advancing the
proposal. Older proposal rows without this complete manifest fail closed during
coordinator approval and must be reproposed against the current contract.
