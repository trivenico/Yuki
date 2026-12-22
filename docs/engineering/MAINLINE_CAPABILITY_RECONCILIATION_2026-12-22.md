# Mainline capability reconciliation — 22 December 2026

This note records a fresh comparison of selected open capability PRs against the
canonical `main` branch. Presence of a file or passing focused workflow does
not establish end-to-end reachability, authorization, operational readiness, or
production acceptance.

## Canonical entrypoint

- `main.py` remains the lightweight dispatcher for CLI, web, desktop, and
  terminal surfaces. Keep domain composition in runtime modules; do not turn
  `main.py` into a monolith.
- Verified mainline `main.py` blob: `17d4366089cafb1153a5b55eebe8a3f497bed9c4`.

## Recovered capabilities already represented on main

### PR #1492 — 100 bounded specialist profiles

- `automation/specialist_catalog.py` exists on main with blob
  `3bf0d457f2dadcbcf9ea971b9f38871b80ef1e57`, matching the reviewed PR
  candidate.
- `tests/test_specialist_catalog.py` exists on main.
- `automation/local_worker_runtime.py` composes the specialist catalog into
  the existing coordinator/worker runtime.
- `yuki_cli.py` exposes the read-only `agents catalog list` command.
- This is a catalog of bounded profiles, not 100 permanently running agents.
  The PR's core catalog capability is therefore already represented on main;
  do not duplicate it or import the PR wholesale. Verify current CLI and worker
  tests before considering the PR for closure; no PR state was changed.

### PRs #1380 and #1388 — consent-aware learning

- `learning/experience_store.py` exists on main with schema version 2 and
  privacy-minimizing structured task-outcome records.
- `automation/task_runtime.py` contains durable learning-consent capture and
  `reconcile_learning_events`.
- The remaining work is to verify the end-to-end composition of consent
  issuance/revocation, task outcome capture, idempotent experience writes,
  owner erasure fencing, and any replay worker lifecycle. Do not infer that
  foundation-model training occurs: this is owner-controlled memory/strategy
  learning, not automatic weight updates.

### PR #1519 — approved skill execution

- `core/approved_skill_runtime.py` exists on main.
- File presence alone does not prove that every CLI, desktop, web, hosted
  specialist, and task-worker invocation passes through this approval boundary.
  Audit all execution entrypoints and exact shared approval/audit dependencies
  before calling this integrated.

## High-risk integration still not recovered to main

### PR #1606 — owner erasure, reservations, learning and runtime integration

- Open draft, head at review time:
  `96eacbaa6c8d3a213689472cc05d0b3edcfd6700`.
- The branch contains substantial reservation-aware inference, worker lease
  renewal, owner-erasure fencing, learning reconciliation, device heartbeat and
  cloud-consent work.
- It is a 1,064-commit, 272-file integration with 42,068 additions and 971
  deletions. Its exact-head Yuki quality-gates workflow failed. Many focused
  workflows passed, including specialist, skill activation, owner-memory,
  inference encryption, device revocation, cloud consent, storage routing and
  workflow-engine checks. The learning workflow was cancelled. These results
  do not certify the full branch.
- Do not merge this stack wholesale. Extract independently testable slices,
  preserve the encrypted inference schema and owner authorization fences, and
  rerun exact-head CI after every reconciliation.

### PR #1088 — reservation cancellation

- Remains a draft stacked on an older inference-reservation base.
- Compare its unique lifecycle behavior against the newer #1606 implementation
  and current main before porting. Do not copy older plaintext payload handling
  or bypass current encryption/AAD contracts.

## Current verified mainline CI snapshot

For commit `3a53e84854669c23edcd879ab640db4be5e2357e`, a later push-workflow
refresh showed 11 completed focused successes: dependency manifest audit,
workflow engine safety, execution evidence staging, Phase 88 read-only tools,
Phase 90 task retries, Phase 91 specialist read-tool integration, Phase 83 task
runtime, Phase 84 specialist coordinator, Phase 85 specialist handler worker,
Phase 89 supervised worker recovery, and Phase 93 engineering workflow.
Native desktop packages remained in progress. Five runs were cancelled:
Yuki quality gates, durable workflow store, built-in authentication, approved
workspace changes, and Phase 82 capability contract gate.

This is not a full CI pass. In particular, Yuki quality gates did not complete
successfully on this source commit. The documentation-only reconciliation
commit does not itself have a workflow run. The latest strict-audit commits
must be tested on their exact heads; empty combined-status responses are not
evidence of success.

## Next safe sequence

1. Run exact-head checks for current main and fix any failures before adding more
   features.
2. Complete durable reservation operation journal/recovery, dual fencing,
   cancellation/release, and worker heartbeat integration in small testable
   units.
3. Compose consent-aware learning with the exact owner erasure fence and
   bounded supervised lifecycle.
4. Audit approved-skill enforcement across every runtime entrypoint.
5. Complete clean-install, upgrade, backup/restore, cross-platform, security,
   observability, and release acceptance gates.

## Engineering policy

- Python remains the canonical orchestration layer; TypeScript remains the UI
  layer.
- Add Rust, CUDA/C++, Triton, JAX, Mojo/MAX only after representative profiling
  demonstrates a material benefit and a tested fallback exists.
- Conversation-driven adaptation means explicit-feedback learning, owner-scoped
  memory, retrieval and strategy evaluation. Do not silently train foundation
  model weights or claim AGI/ASI as achieved capabilities.
- No new PR, merge, branch deletion, or draft closure is implied by this audit.
