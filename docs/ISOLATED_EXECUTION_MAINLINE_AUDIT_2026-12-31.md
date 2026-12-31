# Isolated execution integration audit — 2026-12-31

## Canonical mainline state

Main contains an opt-in gate-first Docker execution foundation: `core/gate_first_sandbox_executor.py`, execution-gate protocol/session/transport, restrictive gate-only Docker argv, exact-container lifecycle, trusted operator host preflight and bounded post-exec monitoring. It requires operator-managed Linux host evidence and is not a generally enabled execution backend.

## Critical integration gap

`core/durable_skill_worker.py` still claims `skill.invoke` tasks and calls `ApprovedSkillRuntime.invoke()` in-process. It does not dispatch through `GateFirstDockerSandboxExecutor`. The gate-first implementation therefore does not make the durable skill worker isolated. Keep untrusted/imported skill execution disabled for general autonomous use; task leases and one-shot approval are not host isolation.

## PR #1585 review

PR #1585 is an open draft based on `integration/digest-bound-sandbox-evidence`, with head `integration/approval-bound-sandbox-execution-foundation`. At review it contained 1,019 commits and 299 changed files; GitHub reported mergeable=true relative to that historical base. Its file inventory includes legacy paths (`api/sandbox_execution.py`, `automation/sandbox_execution_runtime.py`, `automation/sandbox_execution_approval.py`, `automation/sandbox_execution_submission.py`) absent from canonical main. Its own description says the feature is disabled by default, relies on a separately started worker, trusts daemon self-report for rootless diagnostics rather than host attestation, is POSIX-only, and is not production-ready.

**Decision:** do not merge PR #1585 wholesale or infer safety from mergeable=true. Its task, approval, idempotency, artifact and worker-supervision contracts are design references. Reconcile them with current mainline leases, authorization, gate-first execution, evidence, artifact storage and runtime lifecycle before selective recovery.

## Required production integration

1. Persist launch intent bound to owner, task, worker claim, lease generation, execution-spec digest, image/argv digests, workspace identity and approval digest.
2. Revalidate the owner's approval and current lease immediately before launch; consume one-shot approval atomically.
3. Dispatch through the current gate-first executor with verified operator-managed host preflight. No direct-command or in-process fallback.
4. Persist container identity and outcome; represent ambiguous launch/monitor outcomes as terminal unknown and never replay side effects automatically.
5. Reconcile cancellation, lease loss, owner revocation, process crashes, host restart and orphaned containers using exact identity and fencing.
6. Bind bounded output and artifacts to task and owner; keep general task journal results redacted.
7. Add fault-injection, race, restart, cancellation, revocation, output-limit, identity-spoofing and owner-isolation tests.
8. Require exact-head Linux acceptance, supported-platform tests, independent security review and deployment-host validation before enablement.

Keep `main.py` as the lightweight lazy dispatcher. Issue #345 remains open and arbitrary untrusted skill execution remains disabled. This audit is not a production certification; no PR was created or merged.

## Follow-up code-path finding — lease loss does not stop in-process skill execution

A second pass over `core/durable_skill_worker.py` confirms a more specific consequence of the integration gap:

- `_invoke_with_lease_heartbeat()` runs the skill synchronously on the worker thread. A background thread renews the durable task lease.
- If heartbeat renewal fails, the background thread records the exception and stops itself. It cannot interrupt or terminate the running skill invocation.
- The worker checks `heartbeat_errors` only after `runtime.invoke()` returns. A side effect can therefore continue after the durable lease is lost; the eventual worker error does not roll back or prove that the side effect stopped.
- The current one-attempt policy prevents automatic replay, which is necessary, but it does not provide execution cancellation or process isolation. A stale worker may still be running code after ownership has moved or expired.

**Required integration invariant:** the durable worker must not call `ApprovedSkillRuntime.invoke()` for tasks that require isolation. It must dispatch an immutable, approval-bound execution request to a separately supervised process through the current gate-first executor. Lease loss, owner revocation and cancellation must trigger exact-container termination; the supervisor must verify termination and persist an unknown outcome whenever it cannot prove whether the side effect completed. The worker must fence result publication against the same task lease generation. There must be no in-process fallback.

Do not attempt to fix this by merely checking the lease immediately before or after `invoke()`, or by changing heartbeat timing. Those checks cannot stop an already-running side effect. Keep general autonomous skill execution disabled until this invariant is implemented and tested under lease-loss, kill, crash, cancellation, revocation and restart races.


## Historical PR #1585 implementation-level recheck

Re-read the exact PR head `96eacbaa6c8d3a213689472cc05d0b3edcfd6700` and its dedicated execution files against current main:

- The candidate's dedicated `DurableSandboxExecutionWorker` does enforce task-type filtering, one-attempt execution, durable approval verification/consumption and unknown-outcome handling after uncertain completion. These are useful contracts.
- However, the candidate executes through `hackback.sandbox.DockerSandbox.run()`, not the current mainline `GateFirstDockerSandboxExecutor` / per-execution authorization-session / trusted evidence path. Its runner uses Docker command construction and task labels, but it does not bind the live gate identity and supervisor-collected evidence to the current mainline execution-gate protocol.
- Candidate `scripts.run_sandbox_worker` cleans orphan containers before lease recovery and holds a singleton worker lock, but this is not proof that an in-flight process is stopped at the moment a task lease is lost. The candidate's separate `WorkerSupervisor` documentation explicitly states that an in-flight provider call is not forcibly interrupted and the heartbeat remains active until the handler returns.
- Therefore the candidate is not a drop-in fix for the current `DurableSkillWorker` lease-loss hazard. Its one-shot approval, dedicated task-type and durable unknown-outcome patterns may be ported only after replacing its legacy Docker execution adapter with current gate-first execution and adding a trusted cancellation/lease monitor that proves exact-container termination before ownership recovery.
- No code from PR #1585 was merged in this pass. It remains a highly divergent 1,636-ahead / 2,418-behind draft. The existing mainline general skill worker remains an in-process execution path; do not describe the candidate as already integrated.


## Supervised-worker branch and gate-monitor wiring recheck

A further targeted review compared `feat/supervised-sandbox-worker-process` with current main, including its `scripts/run_sandbox_worker.py`, `automation/worker_supervisor.py`, `automation/execution_task.py`, runtime builder and operations guide. The candidate supervisor is a finite polling process with expired-lease recovery and graceful task-boundary shutdown. Its execution worker still uses the legacy `DockerSandbox` adapter. The candidate documentation explicitly treats an in-flight call as non-interruptible; orphan cleanup before recovery is not a lease-loss kill protocol. Do not port this supervisor as if it solves the current stale-execution hazard.

Current main's `GateFirstDockerSandboxExecutor` does accept a `cancellation_check` and its post-exec monitor removes the exact container on cancellation/timeout; the executor also performs final container cleanup and fails closed if cleanup reports failure. But no current-main durable worker wires its task heartbeat/lease loss into that cancellation callback, and no current-main result publication path couples the gate-first execution lifecycle to the durable task lease generation. The pieces exist separately; the safety-critical composition does not.

Required integration contract remains: a dedicated supervised process claims an exact immutable task/approval/spec; heartbeat failure, cancellation, revocation or lease-generation change signals the monitor; the exact container is forcibly removed and daemon-side absence is verified; only then may the worker classify the result as cancelled/unknown; result and audit publication must transactionally prove the same lease generation is still current. Failure to prove termination or ownership leaves an operator-reconciled unknown outcome and must never permit stale result publication or automatic replay.

No branch code was merged in this recheck. Keep general autonomous execution disabled until this contract is implemented and race/crash/restart-tested on exact main.


## Additional worker-fencing and branch review — 31 December 2026

A focused pass compared eight worker/sandbox branches against the exact current main:

- `feat/supervised-sandbox-worker-process`: 1,023 ahead / 3,168 behind; 205 changed files. Broad divergent runtime, API, approval, worker and deployment stack. Its worker remains tied to legacy Docker execution. Not a merge candidate.
- `feat/sandbox-execution-runtime-composition`: 995 ahead / 3,168 behind; 197 changed files. Same historical integration family; not a merge candidate.
- `feat/authenticated-sandbox-submission-service`: 1,007 ahead / 3,168 behind; 199 changed files. Not a merge candidate.
- `integration/digest-bound-sandbox-evidence`: 617 ahead / 2,422 behind; 195 changed files. Adds broad control-plane/runtime changes beyond the evidence concern; not a merge candidate.
- `fix/specialist-worker-cancellation-handling`: only two commits ahead but 3,327 behind. Its two-file patch is from an older specialist-worker implementation and omits current main's resource lifecycle, activation registry, provider-health telemetry and richer authorization/lease contracts. Current main already has explicit cancellation-race handling and lease-heartbeat checks. Do not replace current files with the branch versions.
- `fix/task-expired-worker-failure-fence`: five commits ahead / 2,529 behind, three changed files. The candidate's retry path reads the original task with unscoped `store.get(task_id)` and creates the retry without carrying the authenticated owner ID; current main deliberately uses `_owned_run(actor, task_id)` and persists `owner_id=actor`. This candidate regresses owner isolation and is rejected despite its small diff.
- `feat/skill-worker-fencing`: 29 ahead / 3,243 behind; five new files. The invocation-approval and manifest contracts are potentially useful, but do not by themselves supervise a process or bind result publication to a live task lease. No port in this pass.
- `fix/atomic-worker-lease-terminal-transition`, `security/compose-persistent-skill-runtime`, `feat/durable-worker-central-authorization`, `feat/host-worker-process-manager`, `feat/posix-multiprocessing-worker-adapter`, and `phase89-supervised-worker-recovery` are all highly divergent multi-file stacks. They need focused current-main ports and exact-head tests, not wholesale merge.

One additional persistence detail: `DurableTaskEngine` records `lease_owner` and `lease_until`, but does not issue a unique per-claim lease-generation/token. Its `_owned()` checks worker ID and expiry, and `complete()/fail()/heartbeat()` authorize against that pair. This is weaker than a claim-generation fence when worker IDs can be reused across process lifetimes. Before using this engine as the durable sandbox publication authority, add a monotonic/unguessable claim generation, return it only to the claimant, require it on heartbeat and every terminal transition, and test an old process attempting to publish after a same-ID reclaim. Do not retrofit by weakening existing owner/version checks in `WorkflowRunStore`.

The existing `DockerGateContainerClient.remove_container()` does verify daemon-side absence for the exact full container ID; the monitor and executor already call it for cancellation/timeout/final cleanup. The missing link remains a durable worker that owns the task lease, observes lease loss/cancel/revoke, drives this exact-container kill, and commits only under the same claim generation. Keep the general in-process skill worker and autonomous side-effect execution disabled pending that integration.

No branch code was merged. Branch comparisons are targeted reviews, not an exhaustive review of every repository branch.


## Follow-up implementation — durable worker claim-fence propagation

Mainline commits `c0fc807` and `3497041` / `cc52774` propagate the durable task's exact claim generation through the skill worker's heartbeat and every terminal transition. The worker refuses execution if the claim omits a valid generation. Tests cover the successful claim-bound completion path, fail-closed missing-generation path, successful lease renewal, heartbeat failure, and lost completion response.

This fixes the journal API integration regression, not the sandbox-supervision gap. The skill still runs synchronously in-process. Lease heartbeat failure is detected after the skill returns; it does not terminate a running side effect. General autonomous skill execution must remain disabled pending supervised gate-first execution, exact-container termination, and lease-generation-fenced result publication.

## Audit correction — 31 December 2026 (mainline claim-generation fence)

The earlier paragraph under “Additional worker-fencing and branch review” stating that `DurableTaskEngine` did not issue a per-claim generation is historical and is superseded by the subsequent mainline changes. Commits `1efe58f`, `2ae8fce`, `c116225`, `ec6425e`, `7fb066d`, and `cc52774` add the monotonic claim generation, return the exact generation created by the claim transaction, keep it out of public task listings/audit events, and require it for worker heartbeat and terminal transitions. `DurableSkillWorker` passes the exact token on all those paths and fails closed when it is absent.

This correction does not change the execution-isolation conclusion: the skill still runs in-process; heartbeat failure is observed only after invocation returns; the durable worker is not connected to the gate-first executor's exact-container cancellation and verified-removal path; and durable result/audit publication is not yet composed with the gate-first lifecycle under one generation. General autonomous side-effect execution remains disabled.

The targeted branch comparisons were re-run against main `76290802bdae37e6cc5bdc292c32e490ba8db014`. The supervised-worker branch is now 1,023 ahead / 3,179 behind (205 changed files), sandbox-runtime-composition is 995 ahead / 3,179 behind (197 files), Docker mount-hardening is 935 ahead / 3,179 behind (189 files), and authenticated-sandbox-submission is 1,007 ahead / 3,179 behind (199 files). All four remain divergent historical stacks, not safe merge candidates. These comparisons are targeted, not an exhaustive review of every branch.

