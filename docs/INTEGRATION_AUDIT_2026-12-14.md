# Yuki integration audit — 14 December 2026

## Scope and method

Repository: `trivenico/Yuki`  
Integration branch: `architecture/shared-yuki-application-runtime`  
Audited integration head: `cf12c99f1f518c0c0c39f18ae4414eb948559221`  
Integration PR: [#1498](https://github.com/trivenico/Yuki/pull/1498)

This is a current-head file-set and CI snapshot, not a semantic proof of equivalence. A path already present in the target branch may be inherited from its base rather than changed by PR #1498. Every recovered feature still needs behavior-level tests and runtime composition review.

## Exact-head CI snapshot

At the time of inspection:

- Passed: durable workflow store, durable event inbox, specialist manifest catalog, desired-state deployment control, desktop wake-word UI integration, task owner isolation/desktop worker, approved specialist activation, manifest-authorized specialist read tools, provider worker integration, worker service tests, worker process manager/fleet operations, hosted specialist control plane, canonical launcher/CLI dispatch, persistent skill approval/quarantine, worker fleet lifecycle audit, workflow engine safety, dependency manifest audit, execution evidence staging, and local wake-word adapter.
- In progress or queued: full Yuki quality gates (Ubuntu Qt offscreen smoke was running; cross-platform and installed-CLI matrix jobs were queued), Phase 91 specialist read-tool integration (Ubuntu passed; Windows running; macOS queued), and additional phase-specific checks.
- No exact-head full quality-gate pass was available at this snapshot. Do not infer full-suite success from focused workflow passes.

## Legacy PR reconciliation

The following counts compare changed paths in each legacy PR with the 272 paths changed by PR #1498 at the audited head. Counts are only a navigation aid.

| Legacy PR | Changed paths present in #1498 diff | Missing paths | Assessment |
|---|---:|---|---|
| #1581 bounded specialist results | 8/8 | None | File-set represented; retain regression and allowlist CI evidence. |
| #1584 sandbox evidence and governance UI | 4/15 | 11 evidence/manifest/verifier files and tests | Not integrated as a complete capability. Keep sandbox disabled. |
| #1585 approval-bound sandbox execution | 9/28 | 19 execution API/runtime/approval/worker files and tests | Incomplete foundation only. Do not enable generated-code execution. |
| #1577 canonical launcher | 4/5 | `tests/test_cli_packaging.py` is not in the PR diff | The test file exists on the integration branch; verify behavior via quality gates, not diff membership. |
| #1574 descriptor-relative workspace reader | 6/7 | `.github/workflows/phase88-authorized-read-tools.yml` is not in the PR diff | The workflow exists on the integration branch. Current reader fails closed without required descriptor-relative primitives. |
| #1376 Knowledge Core | 33/33 | None | File-set represented; trusted host session/workspace/membership composition remains a hard prerequisite before enabling retrieval. |
| #1523 persistent skill authorization | 14/14 | None | File-set represented; external skill execution remains quarantined/disabled by default. |
| #1521 external skill quarantine lifecycle | 6/6 | None | File-set represented; catalog enablement is metadata and is not execution authority. |

### Security gates that remain closed

- **Windows filesystem traversal:** the bounded local JSON helper rejects final-component reparse points, but it does not provide race-resistant parent-directory junction/reparse traversal. The descriptor-relative workspace reader fails closed on platforms without the required OS primitives. Do not claim complete Windows workspace traversal protection.
- **Knowledge Core:** retrieval and source verification code do not establish trusted host identity, workspace membership, or policy authority. Keep the default tool runtime deny-all until those dependencies are composed and verified.
- **Sandbox:** manifests/evidence and partial execution-gate foundations are not independent host attestation or validated isolation. Keep Docker/sandbox execution disabled.
- **Events:** durable intake and metadata inspection are not verified webhook intake or authorized execution dispatch. Keep event execution disabled.
- **External skills:** persistent approval and quarantine do not make third-party in-process Python imports safe. Keep external code execution disabled.
- **Cloud/desktop release:** no Oracle Cloud deployment/restore acceptance or Windows desktop packaging/upgrade acceptance is established by these focused CI workflows.

## Entry-point architecture

`main.py` remains a lazy dispatcher: explicit commands route through `yuki_cli.run_cli`; no-argument startup routes to the integrated terminal. API and desktop surfaces retain their own launchers. The shared application runtime remains the service composition root. Do not move service construction into a monolithic `main.py`.

## Next engineering order

1. Finish exact-head CI and resolve any failures before merging #1498.
2. Complete Windows-specific filesystem security with a supported, testable handle-relative traversal design; otherwise retain explicit fail-closed behavior.
3. Close owner-memory and SQLite parent-directory/WAL hardening gaps.
4. Compose Knowledge Core only after host identity, membership, workspace, policy revision and source-verification contracts are concrete.
5. Continue specialist runtime/desktop integration with explicit activation, approval, bounded results, audit and cancellation.
6. Complete Windows desktop acceptance and private Oracle Cloud staging, including secrets, TLS, PostgreSQL, backup/restore, monitoring and recovery.
7. Keep sandbox, event execution and third-party skill execution disabled until their independent security gates pass.

**Release status: NOT READY.** No local test execution is claimed. PR #1498 remains open and must not be merged until exact-head CI, security review, cross-platform acceptance and deployment/recovery evidence are complete.

## Revalidation at `cf12c99` — 14 December 2026

The legacy file-set comparison was rerun against the current 272-path PR #1498 diff. Results remain: #1581 8/8; #1584 4/15 (11 missing); #1585 9/28 (19 missing); #1577 4/5 changed paths (the packaging test exists on the branch); #1574 6/7 changed paths (the authorized-read workflow exists on the branch); #1376 33/33; #1523 14/14; and #1521 6/6. These are path-presence counts, not proof that every behavior is complete or enabled.

Legacy PR #1530 was selectively reconciled after this snapshot: the SQLite parent-directory hardening and durable TaskStore path preparation are now included. The Knowledge Core CLI initialization portion was not copied because its entry surface is not present in this branch. See `docs/LEGACY_PR_INTEGRATION_BACKLOG.md` for the exact scope and remaining gates.

## Revalidation after learning recovery — 14 December 2026

The existing PR #1498 changed-file count is now 279. Selective recovery from legacy PR #1380 adds the consent-separated, privacy-minimizing experience ledger and focused tests; selective recovery from #1377 adds fail-closed training JSONL validation, leakage-group splits, manifest hashing, tests and operator guidance. The implementation remains intentionally disconnected from live task completion and background training because a durable user-controlled consent authority and reviewed training execution lifecycle are not yet composed. See `docs/LEGACY_PR_INTEGRATION_BACKLOG.md` for limits and exact recovered scope.

The latest code head at the time of this audit refresh is `4d33249943db4be83be261442dbe5dc45b83af70`. Exact-head CI has been triggered and is pending. Do not treat queued or pending jobs as passing; no local tests were executed in this environment.

## Revalidation after second legacy recovery batch — 14 December 2026

The active PR #1498 now contains 292 changed paths at head `8659642b0b9b7e7397ccf0bbd3f79620047c5154`. Additional selective recovery from older PRs:
- #1389: per-task-type aggregate outcomes, deterministic minimum-sample learning insights, tests and `yuki learning insights` CLI route.
- #1381: immutable human-gated evolution lifecycle and architecture documentation. It remains an in-memory gate, not a durable candidate scheduler or deployment engine.
- #1385: opt-in desktop wake-word bridge and lifecycle tests. It is not wired into the desktop UI; microphone consent, OS permissions, global mute, licensed model assets and hardware acceptance remain outstanding.
- #1379: local Windows/Linux and OCI deployment/self-hosted-model strategy documentation. It is not infrastructure-as-code or a deployment acceptance record.
- #1388: optional metadata-only `TaskRuntime.experience_recorder` callback and tests. It is not enabled by default; API/desktop hosts must resolve authenticated actors to owner-isolated learning services and re-check consent.

The new learning CLI provides status, separate local-learning/model-training consent controls, aggregate summary/insights and confirmed ledger deletion. The optional task hook does not receive task results or conversation content. Main.py remains a lightweight canonical dispatcher; no service composition was moved into it.

At this refresh the PR remains open/draft and mergeable. The branch is 6 commits behind main and 1,016 commits ahead at the preceding comparison; synchronize/reconcile main before merge. Exact-head CI has been triggered and is pending/queued; the full quality matrix has not passed. No local tests were executed in this environment. Release remains NOT READY.

## Learning API, local task wiring and model registry — 14 December 2026

At head `76f3859937d94f2da78ed24cc9706d621e0481c5`, PR #1498 contains 298 changed files and remains open/draft/mergeable. The learning system now has three connected surfaces:
- CLI consent/status/summary/insights/deletion.
- Authenticated web API `/v1/learning/{consent,summary,insights,history}`, deriving owner identity from the bearer session.
- Local specialist task completion/failure callback, bound to the stable local owner identity and gated by current persistent consent.

The consent store serializes ledger writes with consent changes through its cross-process file lock. Model-training consent remains separate from local learning. Task results and prompts are not passed into the ledger. The authenticated learning API and local task integration have focused tests committed; exact-head CI is queued/in progress and has not yet confirmed these additions.

Selective recovery from #794/#797: added a hardened local artifact manifest/hash registry, tests, model program documentation and provider-free `yuki model-verify`. The registry verifies metadata and file hashes only; it does not load weights, run inference, train or activate models. The historical toy byte-level training prototype from #797 was deliberately not promoted into the product runtime.

Further audit of legacy PR #1464 found it is still an open draft based on `feat/specialist-audit-operations-console`, with 4,217 commits and 466 changed files. Only 86 of its paths are present in PR #1498's changed-file list; 380 are not. Representative incident scheduler/projector and task orchestration modules are absent from both the integration branch and main. This PR is a large stacked feature branch, not a safe merge candidate. It needs dependency-by-dependency review; do not merge it wholesale.

PR #820's portable bundle assembler is not recovered. The old patch is a build-time copy operation only; it does not deliver signed Windows installation, upgrade, rollback, OS integration or clean-machine acceptance.

At this refresh, the branch remains 6 commits behind main and 1,033 commits ahead. Reconcile the six base commits before final merge review. No local tests were run in this environment. Release remains NOT READY.

## Exact-head validation refresh — 14 December 2026

Latest integration head: `8fa29ed40479997bc25202de5662a4ba97559927`; PR #1498 reports 298 changed files, open/draft/mergeable. Its actual base is `cli/brain-command-surface`; comparison against that base is 933 commits ahead and 0 behind. A separate comparison against `main` reports 1,038 ahead and 6 behind, so do not confuse the PR's base-branch mergeability with synchronization against main.

On this exact head, the durable workflow store tests and dependency manifest audit have completed successfully. Workflow engine safety tests completed successfully. Execution evidence staging was queued/pending, and the 13-job Yuki quality matrix was still running/queued (Ubuntu Python 3.11 had started). No conclusion is claimed for the full matrix or the new learning/model-registry tests until their exact jobs finish. No local tests were run in this environment.


## Owner-scoped learning CI correction — 14 December 2026

The exact PR #1498 head before this correction was `5e0cd08e365e3a7bd8ba2d3ec379a69d9baf79c5`. Its `task-owner-isolation` workflow failed in two local-worker learning tests: the tests directly claimed queued tasks without passing the owner filter, while the runtime correctly creates owner-scoped workflow rows. The claim returned `None`, and the tests dereferenced `claimed.version`.

Corrected `tests/test_local_worker_runtime.py` to pass the configured local operator owner to all three learning-test claims. This is a test-fixture correction; production owner scoping is unchanged. The correction commit is `90851c8745cb364927cd2765db16f871acde696d`. Exact-head CI has not yet been returned for this new commit. The prior failed run is not considered cleared until the rerun passes.

At the latest repository check, PR #1498 remains open/draft/mergeable with 298 changed files. Comparison against `main` reports 1,039 commits ahead and 6 behind. Several exact-head jobs from the preceding run passed (including workflow safety, durable workflow storage, dependency audit, worker fleet, specialist activation, launcher, and wake-word checks); quality gates and some integration jobs remained queued or in progress. The owner-isolation job failed as described above. No local tests were executed in this environment.

Legacy PR #1388 was rechecked: it remains open/draft and stacked on #1380. Its optional task outcome callback has been selectively integrated into the consolidated branch, but the legacy PR itself is not merged. Keep reconciling legacy stacks by dependency and semantics; do not merge divergent branches wholesale.
