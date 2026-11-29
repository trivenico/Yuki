# Gate-first sandbox session and protocol blocker audit

**Review date:** 2026-11-29  
**Scope:** PR #1346 gate-first Docker execution path  
**Disposition:** implementation blocked; no execution protocol has been invented.

## CI evidence

At PR head `f997c5ce63c0490c1ddc47fe7cffa90152513ea1`, the focused **Gate process observer / Linux** job completed successfully (job `141331115325`). This verifies that focused observer/protocol regression job only; it is not a full executor or disposable-container acceptance test.

The full Python 3.11 test jobs on Ubuntu, macOS, and Windows failed during pytest collection (jobs `141331115293`, `141331115333`, and `141331115280`). All three logs identify:

```
ModuleNotFoundError: No module named 'core.execution_gate_session'
```

The failing import is at module scope in `tests/test_gate_first_sandbox_executor.py`. Dependency installation and Python compilation completed before collection. The failure is a repository-wide missing-module blocker, not a platform-specific runtime failure. The installed-CLI jobs and several other focused workflow jobs completed successfully, but they do not replace the full-suite gate.

## Repository evidence

The recursive PR tree contains:
- `core/gate_protocol.py` and `tests/test_gate_protocol.py` (bounded canonical framing, envelope validation, HKDF, and HMAC primitives)
- `core/gate_process_identity.py` and `evaluation/gate_process_observer.py` (validated identity value object and a composed pidfd/procfs/namespace/pinned-cgroup observer)
- `core/gate_first_sandbox_executor.py`
- `core/execution_gate_docker_lifecycle.py`
- `core/gate_first_post_exec_monitor.py`
- `core/sandbox_executor.py`
- `tests/test_gate_first_sandbox_executor.py`

It does not contain:
- `core/execution_gate_session.py`
- `core/execution_gate_docker.py`
- an executable gate artifact or source
- an implemented/versioned gate wire-protocol contract; `docs/GATE_FIRST_PROTOCOL_V1_DESIGN.md` is a proposal, not an executable protocol specification
- a production session implementation with peer authentication, replay handling, and authorization release state machine

Repository code search and commit history for `core/execution_gate_session.py`, `ExecutionGateAuthorizationSession`, `build_gate_container_create_argv`, and `gate_identity_binder` did not find an authoritative implementation in this repository. Related architecture documents require host-observed evidence bound to the exact container/runtime identity and explicitly reject caller-supplied booleans or daemon self-report as attestation.

## Existing executor contract

The current caller requires an `ExecutionGateAuthorizationSession` constructed with:
- private gate directory
- task ID, worker ID, immutable execution-spec ID and image
- expected host UID and trusted UID resolver
- trusted exec observer
- bounded listener and exec-observation timeouts

The session surface consumed by the executor is:
- `private_gate_directory`
- `gate_arguments`
- `open()`
- `bind_gate_identity(...)`
- `release(...)`
- `close()`

The collector factory receives `session.bind_gate_identity` and `session.release`. It is expected to return only after the exact approved argv has been observed in the same gate PID whose identity was bound. The executor then publishes the started event and begins post-exec monitoring.

The missing Docker argv builder must create a gate-only container. It must not launch the workload command directly. There is no acceptable direct-command fallback.

## Why a compatibility stub is unsafe

A module that merely exposes the expected class and methods would make test imports pass while leaving the security boundary undefined. In particular, it would not establish:
- mutual identity binding between host supervisor, gate process, container ID, task, worker, and execution-spec digest
- authenticated and integrity-protected protocol messages
- freshness, nonce/replay protection, bounded framing, and strict parsing
- a one-shot release state machine that cannot release before authorization
- proof that the observed exec event belongs to the bound gate PID and exact immutable argv
- safe behavior on timeout, cancellation, disconnect, malformed messages, PID reuse, and partial release
- teardown and reconciliation semantics when session close or container cleanup is uncertain

The existing fake session in the executor unit test is a test double only; it is not a protocol specification or evidence of a real implementation.

## Required next engineering sequence

1. Define a versioned gate protocol and threat model, including the gate executable's source, build provenance, immutable digest, and deployment ownership.
2. Define host-side peer authentication and container/process identity binding, including PID start-time and namespace/cgroup evidence where applicable.
3. Define canonical authorization payload and one-shot release transitions. The release must bind task, worker, owner, execution-spec digest, image digest, policy digest, exact argv, workspace snapshot, container ID, and a fresh nonce.
4. Specify bounded message framing, maximum sizes, deadlines, replay rejection, malformed-input behavior, and cancellation semantics.
5. Implement the gate executable and host session together; neither half alone is sufficient.
6. Implement `core/execution_gate_docker.py` as a gate-only OCI/Docker create contract with no workload argv or secret mounts.
7. Add adversarial protocol tests: forged peer, wrong container, PID reuse, changed argv/spec/image/policy, replayed release, duplicate release, truncated/oversized frames, disconnect at every state, observer timeout, cancellation, and failed teardown.
8. Add disposable Linux host acceptance tests for the actual namespace, cgroup, mount, network, seccomp, LSM, and cleanup controls. Host capability declarations and Docker self-report remain diagnostic.
9. Keep the execution path disabled until independent security review and acceptance evidence exist.

## Current status and limitations

- The executor remains gate-first and has no direct execution fallback.
- The gate session and Docker argv builder remain absent.
- Protocol framing/crypto primitives and a host-side process identity observer now exist, but neither implements peer authentication, container-runtime PID correlation, one-shot authorization release, or exact exec-event proof.
- A focused Linux CI job now runs the observer/protocol regression suites independently of the full-suite collection blocker.
- No gate executable was built or launched.
- No Docker daemon was contacted and no workload was executed.
- The audit is source/test/CI evidence only; it does not claim an exploit or a runtime compromise.

**Decision:** preserve fail-closed behavior. Implement the protocol and executable as one reviewed vertical slice rather than adding import-only stubs.

## Follow-up: trusted cgroup mount-root adapter remains a blocker

The Docker inspect-to-PID slice is not yet a complete runtime lifecycle identity adapter. `GateContainerRuntimeIdentity` currently carries the daemon-reported container ID, generated name, host PID, image reference, and labels. It intentionally does not invent a cgroup path or claim that a caller-provided cgroup directory descriptor is trusted.

The existing descriptor-pinned cgroup helpers require the supervisor to supply an already authenticated cgroup v2 mount-root FD and the expected relative cgroup path. `pin_cgroup_mount_root` duplicates a directory descriptor and checks its mount identity is readable; the pinned membership verifier additionally matches that mount ID against the target process's cgroup2 mountinfo entry. These primitives do not themselves discover which delegated cgroup subtree belongs to the exact Docker container, prove the supplied descriptor is the intended mount root, or establish compatibility across differing host/container cgroup namespaces.

A production adapter must therefore be tied to the configured Docker/runtime deployment, not infer paths from labels or assume a universal `docker/<id>` layout. It must establish, from host-owned configuration and kernel/runtime metadata, the cgroup v2 mount namespace/root descriptor, the exact container's cgroup directory, and the process-to-container relationship; it must fail closed for unsupported cgroup drivers, rootless mode, private cgroup namespaces, or ambiguous mount mappings. It also needs descriptor ownership and cleanup semantics, including closing every duplicated FD on failure and after observation.

Until that adapter has real Linux integration coverage on supported Docker configurations, `observe_gate_container_process_identity` remains a composition helper requiring trusted cgroup inputs. No authorization release or workload execution is enabled by this work.


## Immutable-ID cleanup hardening

The Docker lifecycle cleanup API now accepts the original CreatedGateContainer record and removes by its full immutable container ID, not by its reusable generated name. After every rm attempt—including a zero exit status—it requires a successful daemon-side container listing filtered by that exact full ID and empty output before reporting cleanup success. Ambiguous daemon state, malformed output, or a remaining matching container is a hard failure. Duplicate monitor/executor cleanup is idempotent only for IDs whose absence was confirmed. This improves cleanup correlation but does not solve daemon compromise, host supervisor provenance, cgroup-root authentication, or runtime acceptance.


## Docker CLI output resource bound

The production Docker CLI execution path now uses nonblocking pipe draining with a combined 256 KiB stdout/stderr ceiling and a monotonic operation deadline. It kills the CLI and fails closed if output exceeds the ceiling or the deadline expires. The injected runner remains a test seam and is checked for output size after it returns; production must not configure an arbitrary runner. The Docker log path retains its separate 64 KiB stream ceiling. This bounds Yuki-side CLI buffering, not Docker daemon memory or the amount of work performed inside the daemon.


The bounded Docker CLI runner also starts each production CLI in a dedicated process
group/session. If its deadline or output ceiling is exceeded, cleanup sends SIGKILL
to that process group rather than only killing the direct CLI PID; this prevents
ordinary descendants that inherited stdout/stderr from keeping the pipes open.
This is still client-side process cleanup: it does not prove that a request already
accepted by the Docker daemon has been cancelled or rolled back. Daemon-side state
must continue to be reconciled using immutable container IDs and verified absence.

## Authorization binding handoff gap (2026-11-29)

- GateFirstDockerSandboxExecutor validates the current task owner and worker lease locally, but constructs the session with only the task ID, worker ID, spec ID, image, expected UID, and observer callbacks.
- The collector factory receives only the session binder and release callbacks. Its invocation receives task ID, worker ID, generated container name, execution-spec object, and sandbox profile; it does not receive the task/lease record or an explicit lease-generation value.
- The executor resolves the workspace path for Docker create, but does not retain/pass a separately authenticated workspace snapshot identity to the session or collector.
- AgentExecutionSpec defines role, instructions, capabilities, and budget, but does not itself expose canonical persisted bytes, a digest, or a lease generation.
- The session constructor surface therefore cannot, by itself, bind the complete authorization object described in the v1 design. A collector closure might obtain some values from other trusted services, but that provenance and consistency contract is not explicit or testable from the current executor API.

Before implementing ExecutionGateAuthorizationSession, define a typed, immutable host authorization context created from the authoritative task store and workspace resolver. It should carry the lease generation/token digest, owner and worker binding, canonical persisted spec bytes plus digest, image and policy digests, exact argv and environment allowlist, workspace snapshot identity, and exact container/process identity. The executor must pass or cryptographically bind that context to the collector/session; no field may be accepted from the gate. Tests must mutate each field between lease validation and release and prove that release is denied. If the task store cannot provide a stable lease generation or canonical persisted spec, that is a prerequisite gap—not a reason to synthesize one locally.

This is an API/authorization provenance blocker, not a demonstrated exploit. No production code or execution behavior was changed by this audit note.


## Authoritative task-store and lease provenance gap (2026-11-29)

A follow-up inspection of `automation/workflow_store.py`, `automation/task_runtime.py`, `automation/agent_task_journal.py`, and `automation/agent_execution_spec.py` confirms that the current durable workflow contract cannot yet supply the authorization context required by the gate-first executor.

- `WorkflowRun` exposes `run_id`, state, general `version`, attempts, `lease_owner`, and `lease_expires_at`; it has no owner ID or execution-spec ID field.
- `WorkflowRunStore.claim_next` sets worker ownership and expiry and increments the general workflow version. Progress/event writes and lease renewal also advance that same version. It is therefore a compare-and-swap revision, not a dedicated lease generation.
- The workflow lease has no dedicated random fencing token or immutable lease-epoch field. Worker ID plus expiry is not sufficient to distinguish an old lease from a later lease held by the same worker identity.
- `TaskRuntime.TaskRecord` is a projection of `WorkflowRun` and does not add owner or execution-spec identity. `AgentTaskJournal` validates the worker and expiry but does not mint a separate lease credential.
- `AgentExecutionSpec` is a frozen in-memory dataclass with bounded fields, but has no canonical persisted serialization, schema/version identifier, or authoritative digest. Its immutability does not establish persistence provenance.
- The executor unit test's `SimpleNamespace` supplies `owner_id` and `agent_execution_spec_id` by hand. That fixture does not establish that the production workflow store returns those fields.

Consequently, the executor's current duck-typed task precondition is not yet backed by the inspected canonical workflow-store API. Do not reinterpret `WorkflowRun.version` as a lease generation, hash caller-provided owner/spec fields and call them authoritative, or infer missing fields from task payloads without a separately reviewed trusted composition contract.

Required design work before session implementation:

1. Choose the authoritative task record/store for gate-first execution and define how its owner and immutable execution-spec reference are created, persisted, and read under the same trusted profile boundary.
2. Add a dedicated monotonically increasing lease epoch or an unguessable per-claim lease token, with atomic claim/renew/release semantics. A renewal must preserve the current epoch/token; a subsequent claim must get a new one. Expired or superseded credentials must be rejected at release time.
3. Define a versioned canonical execution-spec encoding and digest over all security-relevant fields. Verify the persisted bytes and digest at authorization time rather than trusting a caller's dataclass instance.
4. Define workspace snapshot identity from the immutable staging/publication mechanism; a resolved path alone is not a snapshot.
5. Make the executor consume a typed record/context from this authority and add race tests for lease renewal, same-worker reclaim, owner/spec mutation, stale task version, and workspace replacement between initial validation and release.

This finding is a missing contract/provenance issue, not evidence of an exploit. No runtime behavior was changed and no workload execution was enabled.


## Dedicated workflow lease-generation implementation (2026-11-29)

Implemented on the PR branch:

- Added `workflow_runs.lease_generation INTEGER NOT NULL DEFAULT 0` with a non-negative CHECK constraint for newly created databases; legacy databases receive the additive column with default 0.
- `WorkflowRun` exposes the dedicated generation.
- `claim_next` increments the generation in the same atomic update that changes queued to running.
- The generic `transition(..., to_state="running")` path also increments it, so a second supported acquisition path cannot bypass fencing.
- `renew_lease` intentionally preserves the generation while extending expiry.
- Terminal/interruption transitions retain the last generation for audit; a later transition back to queued and subsequent acquisition increments it.
- `TaskRecord` and `TaskSummary` expose the generation to trusted runtime consumers.
- Added store tests for generation 1 on claim, stability across renewal, and generation 2 when the same worker ID reclaims after a failed task is requeued.

Important boundary: this is a monotonic fencing epoch, not a secret lease credential, owner identity, or proof of a live lease. It does not by itself authorize gate release. The future authorization session must obtain the generation from the trusted store, bind it to the exact task/worker/owner/spec/workspace context, and revalidate it atomically at the release boundary. The generic `transition` API still relies on its existing caller authorization and is not a substitute for the gate-specific claim authority.

CI was triggered for these commits; results must be checked before treating the implementation as verified. No gate session or workload execution was enabled.


## Per-claim lease credential implementation (2026-11-29)

Added a separate credential-bearing workflow claim API:

- `claim_next_with_credential` performs selection, claim, generation increment, expiry assignment, and token-hash persistence inside one `BEGIN IMMEDIATE` transaction.
- It returns a `WorkflowLeaseClaim` containing the claimed `WorkflowRun` and a fresh 256-bit URL-safe bearer token exactly once. The database stores only SHA-256(token), never the plaintext token.
- `verify_lease_credential` checks running state, worker ID, generation, unexpired lease, and token digest; it returns only a boolean.
- `renew_lease_with_credential` rechecks those same fields inside a write transaction and preserves both generation and token while extending expiry.
- A transition away from running and expired-lease recovery clear the persisted token digest. A subsequent credential-bearing claim mints a different token and increments generation.
- Added tests for digest-only persistence, valid renewal, expiry rejection, and stale token rejection after the same worker ID reclaims the task.

Security boundary and migration plan:
- This credential API is additive. Existing `claim_next` and `renew_lease` remain compatibility APIs and are not suitable as authorization for gate release. The gate-first executor must use only the credential-bearing path and token-checked operations.
- Existing rows migrate with a nullable `lease_token_hash`; legacy active leases have no credential and cannot be upgraded into a gate authorization without a fresh claim.
- The token is a bearer secret: callers must keep it in process memory, never put it in task events/logs, and never expose it to UI or model context.
- Token hash plus generation is still not a complete authorization context. Owner identity, canonical execution-spec digest, workspace snapshot, policy/command binding, and atomic final release-time revalidation remain outstanding.
- CI is required to validate the implementation; no local execution or passing-test claim is made here.


## Credential-fenced task terminal operations (2026-11-29)

Extended the lease credential boundary into task lifecycle writes:

- `transition_with_event` now accepts lease generation and bearer token for credential-backed worker success/failure transitions and verifies both against the persisted digest inside the same `BEGIN IMMEDIATE` transaction that changes state and appends the terminal audit event.
- Successful/failed terminal transitions clear the token digest atomically with lease owner and expiry.
- `TaskRuntime.complete` and `TaskRuntime.fail` pass the optional credential pair through to that transaction. Credential-backed claims reject calls that omit the credential or provide a stale/wrong value.
- `TaskRuntime.renew_lease` exposes the credential-aware store renewal path. The legacy store renewal API explicitly refuses credential-backed leases, preventing omission of the token from downgrading the check.
- Expired lease recovery also clears the token digest, including the evented recovery transaction.
- Added task-runtime tests for missing-token rejection, wrong-token rejection, valid completion/failure, and terminal digest clearing.
- Added a backward-compatible schema migration for existing databases to add nullable `lease_token_hash`.

Compatibility limitation:
- Legacy `claim_next` still creates leases without a credential for existing callers and tests. Those leases remain outside the gate authorization trust boundary. Gate-first execution must exclusively use `claim_next_with_credential`, `renew_lease_with_credential`, and credential-bearing terminal transitions. A later cleanup should migrate remaining trusted worker callers and remove legacy worker mutation paths rather than silently treating worker ID as a secret.
- Generic non-gate workflow transition APIs remain broader than the future gate release contract. They must not be treated as proof of gate authorization.


Additional bypass closure:
- The generic `WorkflowRunStore.transition` API now refuses success/failure transitions for rows carrying a lease-token digest. Those credential-backed transitions must go through `transition_with_event`, which checks the token and generation inside the atomic state-plus-audit transaction.
- Added a regression test proving a caller cannot complete a credential-backed task through the generic transition API.
- This does not remove legacy ID-only lease flows; those remain explicitly outside the gate-first trust boundary and still need migration/removal.


## Credential-fenced progress and artifact events (2026-11-29)

- `WorkflowRunStore.append_task_event` now accepts worker ID, lease generation, and bearer token.
- For `task.progress` and `task.artifact` events on credential-backed leases, it validates running state, current lease owner, generation, unexpired lease, and SHA-256 token digest inside the same `BEGIN IMMEDIATE` transaction that increments task version and inserts the event.
- `TaskRuntime.record_progress` and `record_artifact` pass those credentials through.
- Added tests proving missing and incorrect credentials are rejected, while valid credentials can append both event types in order.
- This protects credential-backed claims; legacy claims without a token digest still use compatibility behavior and are not accepted as gate authorization.
- Event payloads contain progress/artifact metadata only; the bearer token is never inserted into event payloads or task records.


## Task runtime credential-bearing claim facade (2026-11-29)

- Added `TaskRuntime.claim_next`, protected by the dedicated `task:claim` authorization capability.
- The facade uses `WorkflowRunStore.claim_next_with_credential` and returns a `TaskLeaseClaim`: a normal `TaskRecord` plus a separate one-time bearer token.
- The token is deliberately not added to `TaskRecord`, `TaskSummary`, list/get projections, or task event payloads.
- This gives worker integrations a single runtime-level entry point for credential-bearing claims, renewal, progress/artifact writes, and terminal state changes.
- Existing legacy claim callers still exist and must be migrated before legacy ID-only worker operations can be removed.


## Specialist worker migration to credential-backed claims (2026-11-29)

- `SpecialistTaskWorker.run_once` now claims through the authorized `TaskRuntime.claim_next` facade rather than the legacy worker-ID-only store claim.
- The worker service actor must hold the explicit `task:claim` capability.
- Completion and failure now carry the exact claim's lease generation and one-time bearer token.
- The session-revocation regression test now intercepts the credential-bearing claim path, preserving coverage of revocation between claim and provider dispatch.
- The legacy `WorkflowRunStore.claim_next` API remains for compatibility and other callers. It is not a gate-authorized claim and must be removed or isolated after all production callers have migrated.
- Remaining audit scope includes any other worker integrations and direct store mutation APIs; this migration alone does not establish exclusive credential enforcement across all Yuki task engines.


## Terminal event append bypass closure (2026-11-29)

- `WorkflowRunStore.append_task_event` now rejects `task.completed`, `task.failed`, `task.cancelled`, and `task.interrupted` unconditionally.
- Terminal events must be committed by `transition_with_event`, which validates the resulting state and lease credential in the same transaction.
- Added a regression test showing a credential-backed running task cannot receive a standalone terminal event or have its version advanced through that path.


## Legacy terminal-state transition fence (2026-11-29)

- The generic `WorkflowRunStore.transition` now rejects every terminal-state mutation (`succeeded`, `failed`, `cancelled`, `interrupted`) while a credential-backed lease hash is present.
- Credential-backed terminal lifecycle changes must use an atomic, explicitly authorized lifecycle path; worker success/failure additionally require the lease token and generation.
- Expanded regression coverage to all four terminal states. This prevents a stale or uncredentialed caller from cancelling/interruption-marking a live credential-backed claim through the legacy generic mutator.


## Worker supervisor claim capability and CI finding (2026-11-29)

- The specialist worker's runtime-level claim facade requires the explicit `task:claim` capability. The worker supervisor uses that same worker service actor, so its authorization fixture must include `task:claim`; the supervisor itself does not receive a bypass.
- CI on the preceding head exposed missing `task:claim` grants in the worker-supervisor test fixture. The fixture has been updated to match the intended capability contract.
- CI also continues to expose the pre-existing full-suite collection blocker: `core.execution_gate_session` is imported by tests but does not exist yet. This is a real implementation blocker, not a test to skip.
- The store's legacy `claim_next` remains callable for compatibility and still produces tokenless legacy leases. Tests and any remaining legacy consumers must be migrated before removing that path. Credential-backed leases are protected by the new APIs, but the task system is not yet exclusively credential-fenced.


## Atomic terminal-event regression follow-up (2026-11-29)

- CI found one coordinator dependency test manually composed a legacy terminal state transition followed by a standalone `task.completed` event.
- That test pattern bypassed the invariant that terminal state and terminal journal event commit in one transaction. The test now uses `transition_with_event`, supplying the legacy worker identity for its deliberately tokenless compatibility lease.
- This change is limited to the test's lifecycle simulation; production specialist workers continue to use credential-backed claims and terminal transitions.
- The public standalone terminal-event rejection remains in place. Do not weaken it to preserve a test helper pattern.


## Running-task cancellation safety fence (2026-11-29)

- Review found the lifecycle transition table allowed `running -> cancelled`. The public runtime cancellation API could therefore mark a task terminal and clear its lease while a synchronous handler was still executing.
- This is not a safe cancellation protocol: changing the database state does not stop an in-flight provider/tool side effect. The worker could finish the side effect after the task had been marked cancelled, leaving an ambiguous outcome and no valid completion lease.
- The transition table now rejects `running -> cancelled`. Queued and waiting-approval tasks can still be cancelled; active tasks must finish or reach the explicit expired-lease recovery path.
- Added a regression test proving a running credential-backed task remains running and its lease credential remains valid when cancellation is attempted.
- This is deliberately conservative. Re-enable active cancellation only after a real cooperative cancellation protocol can interrupt or terminate the execution boundary and reconcile side effects atomically. A database status flip alone is insufficient.


## Agent TaskStore running-cancellation fence (2026-11-29)

- A second lifecycle implementation, `yuki_agent_runtime.TaskStore`, allowed `cancel()` to transition a running task to cancelled and clear its worker identity and lease expiry while the handler could still be executing.
- `AgentWorker` has cooperative status checks, but those checks cannot guarantee interruption of a synchronous provider/tool side effect or eliminate the race between a check and a side effect.
- `TaskStore.cancel()` now rejects running tasks and only updates queued tasks. The queued update includes an explicit `status='queued'` predicate inside the transaction.
- Added a store-level regression test asserting a rejected running-task cancellation preserves state, worker ownership, lease expiry, and the event ledger.
- Updated the worker-level test to attempt cancellation from inside a running handler, verify it is rejected, then verify the handler can complete under its still-valid lease.
- This closes the database lease-invalidation bypass; it does not make synchronous handlers forcibly cancellable. A future active-cancellation feature needs a real cooperative/interruptible execution contract and side-effect reconciliation.


## Cross-engine lease fencing review (2026-11-29)

A review of the two independent durable queue implementations found a stale-attempt ownership gap that is separate from the already-fixed running-task cancellation issue:

- `core.durable_task_engine.DurableTaskEngine` identifies a live claim by task state, `lease_owner`, and expiry. Its `fail()` path can requeue a task for retry and clears the owner/expiry. If the same worker ID claims the retry, a delayed handler from the previous attempt can satisfy the new attempt's owner check and call `complete()` or `fail()` against the newer claim. The attempt count is recorded but is not supplied to or checked by the mutation methods.
- `yuki_agent_runtime.TaskStore` has the analogous shape: retryable `fail()` returns a task to queued and clears worker ownership; `claim_next()` increments `attempts`; `_finish()` checks only running status and worker ID (plus lease expiry), not the attempt that originally claimed the task. A stale handler can therefore be confused with a later claim by the same worker ID.
- Worker IDs are identities, not per-claim credentials. Reusing the same worker process identity must not let an old execution mutate a later attempt.
- The separate `automation.WorkflowRunStore` credential path already demonstrates the required stronger model: a unique per-claim bearer credential plus a monotonically increasing lease generation, checked atomically for renewal, progress/artifact writes, and terminal transitions.

Required remediation before treating either queue as safe for retried concurrent execution:
1. Add a monotonically increasing per-claim generation or unguessable per-claim credential to each engine's persisted task row.
2. Return the generation/credential only in the claim result and require it for heartbeat, completion, failure, rejection, and every other worker mutation.
3. Check state, owner, generation/credential, and expiry in the same write transaction as the mutation and event insertion.
4. Invalidate the prior claim on retry, cancellation, expiry recovery, and every owner/state change.
5. Add deterministic regression tests where attempt one pauses, is failed/requeued, the same worker ID claims attempt two, and attempt one's stale completion/failure/heartbeat is rejected while attempt two remains valid.
6. Inventory and migrate every production caller before removing any compatibility mutation path. Do not treat an optional omitted generation as safe legacy behavior for production execution.

This is an audit finding and remediation requirement, not a claim that these two engines are already fixed. Their retry and worker call sites need to be migrated together; a partial generation column without mandatory mutation checks would not close the gap.

## Specialist worker cancellation test correction (2026-11-29)

- CI on head `322c021e18ef21676c19bc55c2012d06e411e97b` showed the old specialist-worker test still expected a running task to be cancelled by changing its database state. That expectation contradicted the newly enforced safety invariant.
- Replaced it with a regression test asserting that cancellation of a running handler raises `WorkflowTransitionError`, leaves the running lease owner intact, and allows the worker to finish normally after the test releases the handler.
- The test now releases and joins the worker in a `finally` block so an assertion failure cannot leave a blocked thread accessing a temporary SQLite database after cleanup.
- This is a test correction only; no active cancellation protocol or forced interruption capability is claimed.


## Durable queue retry-fencing reachability refinement (2026-11-29)

A follow-up call-site audit narrows the immediate production exposure of the stale-attempt finding:

- The inspected production `core.durable_skill_worker.DurableSkillWorker` claims from `DurableTaskEngine`, but rejects any `skill.invoke` task whose `max_attempts` is not exactly one before invoking the skill. Its exception path calls `fail` on that single-attempt claim, so it does not intentionally requeue a side-effecting skill invocation.
- The inspected production `yuki_agent_worker.AgentWorker` calls `TaskStore.fail(..., retryable=False)` for handler failures and missing handlers. It does not request retryable requeue from its worker exception path. `TaskContext` also uses cooperative state checks, not a hard interruption primitive.
- The generic storage APIs still expose retryable transitions (`DurableTaskEngine.fail` requeues while attempts remain; `TaskStore.fail` defaults `retryable=True`). Those public APIs do not currently require an attempt-specific credential/generation, so a future or external caller that opts into retries can recreate the stale-same-worker-ID mutation risk.
- Therefore, this is a real lifecycle API hardening requirement, but the reviewed built-in worker paths currently constrain side-effecting execution to non-retryable attempts. Do not describe the built-in workers as presently auto-replaying side effects based on this finding alone.
- Before enabling retryable execution in either worker, or adding another consumer of these APIs, make claim generation mandatory for every worker mutation and add the paused-attempt/same-worker-ID regression scenario. Keep the conservative one-attempt policy until then.
- This review did not run the test suite locally. CI remains the authoritative verification path.


## DurableTaskEngine per-attempt mutation fencing (2026-11-29)

Implemented in the durable queue API and built-in durable skill worker:

- Reused the existing persisted monotonic `tasks.attempts` counter as the lease generation. Each successful claim increments it atomically with the queued-to-running transition; it therefore changes on every retry claim without requiring a new schema migration or a separately synchronized counter.
- Worker mutation APIs now require an explicit `lease_generation`: `heartbeat`, `complete`, `fail`, and `reject`.
- The shared ownership check verifies the task is running, the worker identity matches, the lease is unexpired, and the supplied generation equals the current persisted attempt counter, all inside the same `BEGIN IMMEDIATE` transaction as the mutation/event write.
- The durable skill worker captures the generation from its claim result and passes that immutable value through heartbeat, completion, failure, rejection, and exception handling. The heartbeat thread receives the captured generation explicitly; it does not reread a newer task generation.
- Added a deterministic same-worker retry regression: attempt one fails and requeues; the same worker claims attempt two; stale heartbeat/completion/failure/rejection from attempt one are all rejected; attempt two remains owned and can heartbeat and complete.
- Updated durable task engine tests to pass the generation from the claim result. Expired-lease completion is still rejected using the original generation.
- No schema migration was needed because `attempts` was already persisted and monotonically incremented on each claim.

Security boundary and remaining work:
- Worker identity is still useful for attribution but is no longer sufficient authority to mutate a task. The per-attempt generation is a fencing token, not a secret bearer credential; it protects against stale attempts but not a malicious actor who can read the current task row and impersonate the worker.
- All external/custom consumers of `DurableTaskEngine` must be migrated to retain the claim result's `attempts` value and pass it as `lease_generation`. Omitting it is now an API error; no compatibility bypass remains.
- This change applies only to `DurableTaskEngine`. The independent `yuki_agent_runtime.TaskStore` still requires its own attempt-fencing implementation and production-call-site migration.
- CI is required to verify the complete repository because no local checkout/test execution was available during this edit.


## TaskStore per-attempt mutation fencing (2026-11-29)

Implemented the analogous fencing contract in the independent agent-runtime queue:

- `TaskStore.claim_next` already increments the persisted `attempts` counter atomically with the queued-to-running claim. That persisted monotonic value is now the mandatory `lease_generation` for worker mutations.
- `heartbeat`, `complete`, and `fail` require the exact generation captured from the claim result. The transactional ownership checks now validate generation, running state, worker identity, and lease expiry before applying a mutation or event.
- A heartbeat can no longer revive an expired lease. It records `lease_expired_outcome_unknown`, terminally fails the task, clears worker ownership, and never replays the uncertain operation.
- `AgentWorker` passes the captured generation to all completion/failure paths. Its cooperative `TaskContext` also checks that the current attempt still matches the claimed attempt and that the lease has not expired before continuing handler work.
- Added deterministic same-worker retry coverage: attempt one is failed/requeued, the same worker claims attempt two, stale heartbeat/completion/failure are rejected, and the current attempt can heartbeat and complete.
- Added an expired-heartbeat regression to ensure an expired claim cannot be renewed after the fact.
- No schema migration was needed: the existing `attempts` column is persisted and increments on every successful claim.

Boundaries:
- This generation is a fencing token, not a secret bearer credential. It prevents delayed prior attempts from mutating a later attempt, but does not defend against a malicious local process that can read the current row and impersonate its worker.
- Cooperative checks cannot forcibly interrupt a handler blocked inside a provider/tool call. A handler must continue to enforce its own bounded operation deadlines and cancellation semantics; a lease expiring does not prove that an external side effect stopped.
- This change does not provide hard cancellation, provider idempotency, or a gate-first execution boundary.


### Follow-up: deadline-aware heartbeat fencing (2026-11-29)

A final lifecycle review found that a valid running attempt could still renew its lease after its task deadline had elapsed. Although the cooperative worker context checked the deadline and terminal completion also enforced it, the heartbeat API itself did not terminalize the expired task.

- `TaskStore.heartbeat` now checks the task deadline inside the same write transaction after validating the current claim generation and lease ownership.
- An elapsed task deadline transitions the task to failed, clears worker/lease ownership, clears any result, and appends `deadline_expired`; it does not extend the lease.
- Added a deterministic regression that moves the persisted deadline into the past and verifies heartbeat cannot extend the task.
- This is separate from lease expiry: lease expiry records `lease_expired_outcome_unknown` because external side effects may have occurred; deadline expiry records `deadline_expired`.


### Follow-up: legacy TaskStore approval binding (2026-11-29)

The approval-boundary review found that the separate `TaskStore` used by `AgentWorker` represented approval as a mutable boolean. Its `approve()` method wrote an actor label to the event journal, but did not bind that approval to the execution payload or task policy envelope.

Implemented on the PR branch:

- Added a SHA-256 approval digest over task ID, task type, canonical stored payload JSON, deadline, attempt limit, token/time budgets, and approval-required flag.
- Approval stores that digest and records it in the approval event.
- Before claiming approval-required work, the store recomputes the digest in the same write transaction. A mismatch fails the task closed, clears approval/lease ownership, records `approval_digest_mismatch`, and does not dispatch it.
- Added a backward-compatible SQLite column migration. Existing approval-required rows whose old boolean approval cannot prove which payload was reviewed are invalidated and receive `approval_invalidated_legacy`; they must be approved again.
- Added regression coverage for post-approval payload mutation and invalidation of pre-migration approvals.

Limitations retained explicitly:

- This closes approval reuse after mutation of the persisted execution envelope; it does not make a local SQLite database tamper-proof against an attacker who can rewrite both the task and its digest.
- `TaskStore.approve(approved_by=...)` remains a low-level local API. The actor label is not an authenticated identity, and this legacy store does not yet provide session-bound approval expiry/revocation equivalent to `WorkflowRunStore`.
- The primary workflow runtime retains its stronger actor authorization, session revocation, expiry, request-digest and version checks. Do not treat the legacy TaskStore as a substitute for that control plane.


A second pass extended the approval check across the running attempt, not only the initial claim:

- `TaskStore.heartbeat` and terminal mutation paths recompute the approved execution-envelope digest while holding the same immediate transaction used for the mutation.
- If the envelope changes after dispatch, the attempt is failed closed, result and lease ownership are cleared, and `approval_digest_mismatch_during_execution` records `automatic_replay: false`.
- The error explicitly reports an unknown outcome: a handler may already have performed an external side effect before the mutation was detected.
- Added a regression that changes the persisted token budget after claim and verifies that a subsequent completion cannot be accepted.

This remains integrity detection inside the application store, not a defense against a local attacker able to rewrite both the database row and its digest. It also does not provide an authenticated approval session for this legacy API.


## Legacy TaskStore / AgentWorker reachability assessment

A production-composition trace was performed after the approval-digest hardening:

- The installed CLI composition (`core/local_cli_runtime.py`) creates the shared conversation runtime with an empty guarded-tool registry and a deny-all tool authorizer. It does not construct `TaskStore` or `AgentWorker`.
- The web composition (`scripts/run_web.py` and `api/runtime.py`) likewise constructs a deny-all tool runtime and does not construct the legacy task engine.
- The desktop launcher (`ui/desktop/launch.py::_build_services`) constructs `WorkflowRunStore`, `TaskRuntime`, `SpecialistAgentCoordinator`, and the authenticated desktop session/permission authorizer. The desktop controller forwards approval with the authenticated session ID to `TaskRuntime.approve`; it does not construct `TaskStore` or `AgentWorker`.
- Desktop plan dispatch delegates to `SpecialistAgentCoordinator.advance`, which creates workflow tasks. The inspected desktop service composition does not wire `SpecialistTaskWorker` or `WorkerSupervisor` into its lifecycle. Therefore this trace confirms the authorized task/control plane is composed, but does not establish that a production worker executor is currently connected.
- `companion.application` delegates task approval and execution-control APIs to `TaskRuntime`; it does not import the legacy engine.
- The legacy `AgentWorker` module directly imports `TaskStore`. The audited production entrypoints above contain no construction or import of either type. Existing tests exercise this legacy pair.

Security disposition:

1. Do not add a second session/approval system to `TaskStore` merely to make it resemble the primary workflow store. The audited production UI/API/CLI path uses the stronger `WorkflowRunStore` / `TaskRuntime` approval model.
2. Treat `TaskStore` / `AgentWorker` as legacy compatibility/test infrastructure, not an approved production execution path. Any future production composition that wires them must be blocked pending a separate authenticated approval and lifecycle review; do not infer authorization from `approved_by` labels.
3. The production desktop composition currently has a worker-wiring gap: it can propose, dispatch, approve, and manage durable workflow tasks, but this composition trace did not find a worker supervisor lifecycle. A future worker integration must use the credential-bearing `TaskRuntime.claim_next` path, enforce the task/session approval at dispatch, and bind the execution spec, handler/provider identity and sandbox policy to the reviewed task before enabling execution.
4. This is a targeted composition trace of the named entrypoints, not proof that no other optional script, plugin, or downstream consumer imports the legacy module. Re-run a repository-wide import/reachability audit before any legacy worker deployment.


## Specialist worker lifecycle audit (2026-11-29)

The current specialist worker implementation was traced from SpecialistAgentCoordinator.advance through TaskRuntime.claim_next, SpecialistTaskWorker.run_once, WorkflowRunStore.transition_with_event, and WorkerSupervisor.

### What is actually executable today

- The coordinator only dispatches the registered emit action. Its workflow definition contains a bounded text argument and approval flag; unsupported actions are rejected by specialist registry validation and again by the worker.
- build_provider_specialist_handlers accepts only bounded text, selects a role-specific prompt, calls a provider text-generation method, and caps returned text. Its stated contract forbids shell commands, generated-code execution, implicit network access, and workspace modification.
- build_handlers_from_provider_manager holds the provider manager's adapter lease for the synchronous provider call and does not silently fall back when an explicit provider route fails.
- SpecialistTaskWorker claims through the credential-bearing TaskRuntime.claim_next facade, checks current lease/approval/session revocation immediately before handler invocation, and completes/fails with the exact claim generation and bearer token.
- The store checks approval-required task definitions against the persisted request digest, approval expiry, and session revocation during claim. The worker performs a second read-only authorization check immediately before dispatch.
- Terminal success/failure is committed with the terminal event in one transaction and requires the live claim credential. Expired claims are recovered as interrupted with automatic_replay: false; no implicit side-effect replay occurs.
- WorkerSupervisor is explicitly finite-cycle and does not create a background scheduler. Shutdown prevents new claims and waits for active synchronous handlers to return.

### Lifecycle limits and remaining security gaps

1. No lease renewal in the specialist worker. Claims default to a 60-second lease. A provider call that outlives it cannot complete under the expired credential; recovery may mark the run interrupted while the provider call is still active. This is fail-closed for task state, but the external provider outcome may be unknown. Do not lengthen leases as a substitute for a bounded provider transport.
2. No hard provider-call cancellation/deadline. The handler calls the provider synchronously. The supervisor's stop event is checked before another claim, not injected into or used to terminate the provider call. Shutdown timeout returns false and explicitly requires dependencies to remain alive until the handler unwinds.
3. Approval/revocation check is not atomic with a remote provider invocation. The worker's is_execution_authorized check narrows the dispatch race, but logout/revocation immediately after that read cannot retract an already-starting or in-flight provider request. This limitation is documented by the store API itself.
4. The approved task digest does not pin the deployed handler/provider implementation. The task definition binds workflow name and step payload/action/approval fields. It does not bind a digest/version for the handler code, provider adapter, selected provider route/model, or policy bundle. The coordinator persists agent ID and action in plan metadata, while the actual agent-ID-to-role handler mapping is supplied separately at worker construction. Do not treat user approval as approval of a particular provider/model or handler build until this execution identity is added to the immutable approved envelope.
5. The current worker is not the gate-first coding executor. It accepts only emit and returns text artifacts. It has no workspace mount, command execution, patch application, test runner, or gate-session integration. Do not route coding tasks that require file changes or command execution through this worker or reinterpret text output as an applied patch.
6. Desktop composition still does not start a supervisor. ui/desktop/launch.py::_build_services creates the authorized workflow runtime and coordinator, but does not compose handlers, SpecialistTaskWorker, or WorkerSupervisor into DesktopServiceLifecycle. The worker tests exercise the worker/supervisor in isolation; they are not evidence of production worker startup.

### Wiring decision

Keep production worker execution disabled in desktop composition for now. The text-only specialist path can become a separately approved first worker after the immutable task envelope binds the handler ID/version, provider route/model identity and policy digest; provider calls have bounded transport deadlines and an explicit cancellation/outcome-unknown contract; lease handling is designed for calls that can exceed the claim TTL; and the desktop lifecycle has startup rollback, health reporting, bounded cycles and dependency-safe shutdown tests. Any file-writing or command-executing coding agent remains behind the separate gate-first sandbox implementation and acceptance sequence above.


### Follow-up: bind pre-dispatch authorization to the one-time claim credential (2026-11-29)

A deeper stale-attempt review found that SpecialistTaskWorker passed only worker_id to WorkflowRunStore.is_execution_authorized, even though the worker already held the one-time lease token and generation. The method checked running state, worker identity, expiry, and approval/session revocation, but did not verify the attempt's bearer credential. A delayed attempt from the same worker identity could therefore pass the pre-dispatch check after that identity had reclaimed the task, even though its later completion would be rejected by the generation/token fence. This was a dispatch-time gap: rejecting stale completion does not undo a provider request already issued.

Closed on PR branch:
- is_execution_authorized now requires lease_generation and lease_token.
- It validates the credential format and, in the same read snapshot, checks running state, owner, exact generation, non-null credential hash, constant-time hash equality, and live expiry before checking approval digest, approval expiry, and session revocation.
- Tokenless legacy claims are intentionally not accepted by this dispatch authorization boundary.
- SpecialistTaskWorker passes the immutable generation and one-time token captured from its credential-bearing claim.
- Regression test covers a valid first claim, same-worker fail/requeue/reclaim, rejection of the old generation/token pair and mixed new-generation/old-token pair, and acceptance of the second claim's exact credential.

This narrows stale-attempt dispatch but does not make approval revocation atomic with a remote provider call after the authorization read. Provider timeout/cancellation and execution-manifest binding remain separate blockers.
