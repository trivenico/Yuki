# Approval-to-Runner Artifact Binding Audit

Date: 2026-11-29
Reviewed revision: `8a2628d931e23dc9e3bf06eeef53b79753cff1c8`

## Scope

Reviewed:
- `core/coding_task_runner.py`
- `core/sandbox_runtime.py`
- `core/sandbox_policy.py`
- `core/guarded_approval_executor.py`
- `core/authenticated_approval_gateway.py`
- `evaluation/execution_receipts.py`
- `evaluation/runner_artifact_staging.py`
- `evaluation/runner_attestations.py`
- `evaluation/runner_supervisor.py`
- `evaluation/execution_receipt_store.py`
- related coding-task and runner-attestation tests.

## Finding: approval intent is not cryptographically or structurally bound to staged execution evidence

**Disposition: architecture/integration gap; do not classify as a demonstrated remote exploit.**

The generic Docker task runner's `SandboxExecutionRequest` contains image, resolved workspace path, argv command, timeout, memory, CPU and output bounds. Its approval callback returns a boolean. It does not receive or require:
- a `CandidateExecutionManifest` or its digest;
- the candidate ID and candidate payload digest;
- the exact artifact digest/byte count;
- the workspace snapshot manifest digest;
- a runner identity or attestation challenge;
- an approval record ID/revision that is consumed by the runner.

Separately, candidate execution manifests bind candidate metadata, artifact bytes, benchmark and input manifest metadata. Sealed memfd staging verifies and seals artifact bytes. Runner-attestation verification can bind a signed claim to a manifest and loaded artifact digest. These are valuable independent primitives, but the reviewed generic Docker execution path does not require them or demonstrate a composition that carries their identities through approval and launch.

Consequently, an approval callback can authorize the generic command/path request without proving which candidate artifact bytes or workspace snapshot the runner will consume. The separate manifest/attestation features must not be treated as evidence that this generic execution path is bound to them.

## Additional workspace identity concern

`build_docker_argv()` resolves the workspace pathname and embeds that pathname in the Docker bind-mount argument. `run_sandboxed_task()` separately resolves the workspace for the approval request. Neither path is held as a descriptor and the Docker daemon ultimately opens the bind-mount source by pathname at launch. If an actor able to mutate the relevant parent directory can replace the path between validation/approval and daemon resolution, the object mounted need not be the object whose path was approved.

This is a conditional TOCTOU concern: exploitability depends on who can mutate the workspace and its parent directories. The current tests validate request contents and argv behavior but do not exercise a hostile concurrent path replacement or bind the mounted inode to an approved snapshot digest.

## Required remediation before claiming end-to-end approval integrity

1. Introduce one immutable execution-intent object containing owner/session, approval ID and revision, candidate ID/digest, artifact digest/size, workspace snapshot ID/manifest digest, pinned image digest, argv, and all runtime limits.
2. Have the authenticated approval flow persist and approve the canonical digest of that complete intent. Reject stale, replayed, or modified approvals.
3. Make the runner consume that same intent and verify the sealed artifact descriptor and workspace snapshot manifest immediately before launch. Do not accept a path-only approval for candidate execution.
4. Stage workspace snapshots beneath a private runner-owned directory; prohibit untrusted mutation of the parent path. Bind the runner's mount input to a verified immutable snapshot, with read-only mount enforcement.
5. Require a fresh runner challenge/nonce and signed attestation binding the exact manifest digest and loaded artifact digest. Verify it against an independently provisioned runner key and replay store.
6. Add integration tests that alter argv, image, artifact bytes, snapshot contents, approval revision, and path identity after approval; every mismatch must fail before process creation.

## Positive controls observed

- Approval gateway resolves the live authenticated session and checks workflow permissions.
- Guarded approval execution uses a one-shot grant scoped to a registered handler and target scope.
- Candidate manifests are self-integrity checked and bind artifact/input/benchmark digests.
- Sealed memfd staging verifies the artifact digest and required kernel seals.
- Runner attestation verification validates signature, owner, manifest digest, loaded artifact digest, key status, freshness and nonce replay.

## Validation and limitations

- This is a source-level architecture review; no exploit was demonstrated.
- No local tests were run during this pass.
- Existing CI at review time had audit/test and several platform suites passing; several macOS/Windows jobs were still in progress.
- This finding does not change the earlier isolation disposition: the production OS enforcement adapter and complete end-to-end enforcement evidence remain prerequisites for untrusted workload execution.
