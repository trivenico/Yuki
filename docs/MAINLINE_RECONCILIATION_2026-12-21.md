# Mainline reconciliation checkpoint — 2026-12-21

This checkpoint records a read-only audit of the canonical `main` branch, open pull requests, open issues, CI, and historical branches. It is not a production-readiness declaration.

## Mainline contract

- `main` is the canonical integration branch.
- `main.py` remains the single user-facing launcher; implementation stays in cohesive modules and is composed by the launcher.
- Do not wholesale-merge stale or highly divergent branches.
- Do not create replacement PRs for existing work; reconcile useful changes directly into main only after reviewing dependencies, tests, security boundaries, and current interfaces.
- Do not delete branches or force-push as part of routine reconciliation.

Previously verified mainline baseline at the start of this audit:
`a646cb22231ea818486d9651d9158ee236f96c78`.

## Verified external skill contract

The current `docs/EXTERNAL_SKILL_CATALOG.md` correctly states that:
- local staging is supported and catalog records are owner-scoped;
- imported instructions remain untrusted metadata;
- enablement is not execution permission;
- CLI and authenticated desktop service operations exist;
- remote `OWNER/REPO` installation, independently verified commit/path provenance, automated dependency compatibility detection, and a desktop management panel are not complete.

Do not advertise caller-supplied repository/path/commit metadata as verified upstream provenance. Do not enable imported external code execution until provenance, persistent review, per-action approval, and isolated execution are connected and tested.

## Historical branch comparison against main

The following comparisons were made against `main` during this checkpoint. Ahead/behind counts are a screening signal, not a merge recommendation.

| Branch | Ahead | Behind | Assessment |
|---|---:|---:|---|
| `brain/consent-gated-memory-conversation-integration` | 5 | 146 | Smallest memory/conversation candidate; inspect its four-file delta and rebase assumptions before selectively recovering. |
| `feature/task-aware-model-routing` | 2 | 966 | Not transplantable as-is: its router expects provider-runtime APIs absent from main. |
| `brain/api-memory-consent-integration` | 78 | 146 | Broad API, memory and launcher changes; recover only isolated contracts with tests. |
| `security/require-persistent-skill-approval` | 289 | 146 | Broad divergent integration branch; do not merge wholesale. |
| `security/bind-builtin-trust-to-instance-identity` | 304 | 146 | Broad divergent integration branch; inspect trust/provenance changes independently. |
| `feature/owner-managed-external-skill-lifecycle-cli` | 312 | 146 | Main already has owner-scoped catalog lifecycle; branch is too divergent for wholesale integration. |
| `feature/quarantined-external-skill-catalog` | 74 | 966 | Very stale; overlaps later inference and memory work. |
| `feature/approved-agent-knowledge-promotion` | 156 | 966 | Very stale and broad; requires a fresh provenance and consent review. |
| `feature/local-semantic-memory-retrieval-v2` | 75 | 966 | Very stale; do not transplant without current API and isolation review. |
| `feature/reasoning-context-builder` | 1,649 | 966 | Extremely broad integration history; no wholesale merge. |
| `production/phase130-on-demand-skill-catalog` | 0 | 1,095 | Fully behind main. |
| `production/phase131-agent-skill-catalog-integration` | 0 | 1,090 | Fully behind main. |

Additional branches were inventoried across two pages. No branches were deleted and no branch was merged or force-updated during this audit.

## Open work that remains material

- External skills: remote pinned GitHub importer, dependency compatibility report, desktop UI, cross-platform concurrency tests.
- Skill execution: persistent review tied to exact content digest and registered instance; trusted built-ins must be distinguished by provenance rather than name-only allowlists.
- Cloud inference: propagate fresh owner/task/prompt/provider-destination consent into the actual provider dispatch and cover retries, streaming, cancellation and replay.
- Memory: owner-scoped retention, erasure fences, provenance and conversation integration.
- Production: complete cross-platform full-suite gate, durable task recovery/idempotency, isolated execution, bootstrap and packaged-install acceptance.
- Desktop onboarding: provider setup, OS-backed secret storage, first conversation, permissions and recovery UX.

## CI snapshot

Quality-gate run `50740444379` was still in progress at the time of inspection:
- installed CLI jobs for Python 3.10, 3.11 and 3.12 on Ubuntu/Windows passed;
- Ubuntu desktop Qt offscreen smoke passed;
- Python 3.12 Ubuntu and Python 3.11 Ubuntu full-suite jobs ended in failure after runner shutdown signals were reported in the prior log inspection; these are not evidence of passing tests;
- Python 3.10 Ubuntu and Python 3.11 Windows full-suite jobs were still running.

The native desktop package workflow `50740444324` completed successfully for unsigned Ubuntu and Windows bundles and provenance attestation. Signing, install/upgrade/uninstall acceptance and end-to-end first-run verification remain outstanding.

## Engineering policy

AGI/ASI remain research aspirations, not demonstrated product capabilities. Improve Yuki through measurable, consent-controlled memory and retrieval, evaluated reasoning/planning, feedback-based adaptation, tool reliability, and resource efficiency. Everyday conversation must not silently retrain foundation-model weights. Add CUDA/C++, Triton, Rust, JAX, Mojo/MAX or TypeScript only where a measured workload and supported deployment justify the complexity.

A green subset of CI or a successful package build is not a production-readiness certificate.


## Follow-up audit — 2026-12-21 06:45 UTC

- Canonical `main` is still `c219c07122556a9e1fa66ee41a7070092dbfba2c` (`fix(skills): reject malformed GitHub blob responses`).
- The public GitHub importer is narrower than full Agent Skills repository compatibility: it imports one pinned `SKILL.md` only. It verifies commit/tree/blob identity and rejects executable or symlink blobs, but does not yet fetch sibling resources, create a full file preview, detect all runtime/dependency requirements, or support private repositories.
- The top-level lifecycle description previously conflated local caller-supplied provenance with independently verified remote Git provenance. This follow-up separates those trust levels.
- Desktop authenticated catalog operations exist at the service/controller layer; a user-facing desktop management panel remains outstanding. Catalog enablement is metadata only and never grants execution.
- Do not mark issue #368 complete until dependency compatibility, complete remote resource preview/import, desktop UI, and Windows/Linux lifecycle/concurrency tests have evidence.
