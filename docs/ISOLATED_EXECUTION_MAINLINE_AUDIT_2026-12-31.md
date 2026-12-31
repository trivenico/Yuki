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