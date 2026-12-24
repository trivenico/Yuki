# Project Glasswing review and defensive-security plan for Yuki

**Reviewed:** 2026-12-22  
**Target branch:** `main`  
**Scope:** Defensive assessment of Yuki's own repository and systems the owner is authorized to test.  
**Status:** Architecture and implementation plan; no third-party code or exploit payloads copied.

## Executive summary

Anthropic's Project Glasswing is a defensive cybersecurity initiative launched on 7 April 2026. It gives selected organizations access to Claude Mythos Preview to help secure critical software. Anthropic's public updates describe a growing partner program, vulnerability discovery at scale, and a security harness made available to qualifying security teams. On 6 October 2026 Anthropic described an expanded Cyber Verification Program with access tiers for vetted security professionals. These are restricted programs; Yuki must not assume access to Mythos Preview or the program's private tooling.

The strongest lesson is the workflow around the model, not a dependency on one frontier model:
1. map a codebase and its trust boundaries;
2. generate a threat model and prioritize attack surfaces;
3. run bounded specialist scans over isolated components;
4. triage and deduplicate findings;
5. reproduce and validate each finding with evidence;
6. propose the smallest safe patch;
7. run focused regression tests plus the full relevant quality gates;
8. require human review for consequential changes and track remediation to verified closure.

Yuki should build this as a defensive, owner-authorized repository security capability. It must not become an unrestricted exploit agent.

## Publicly described Glasswing patterns

### 1. Repository mapping and threat modeling

Anthropic describes a harness that maps a codebase, coordinates scanning subagents, triages findings and writes reports, together with a threat-model builder that identifies potential targets and prioritizes scanning. Adopt the workflow pattern:
- discover repository structure, entrypoints, runtime composition and deployment manifests;
- map principals, trust boundaries, secrets, data stores, network egress and side-effecting tools;
- identify externally reachable interfaces and privilege transitions;
- rank risks by exploitability, impact, exposure and confidence;
- retain the source path, symbol, line range, evidence and affected configuration for every finding.

### 2. Bounded specialist analysis

Use Yuki's existing agent catalog/orchestrator and task journal. Assign bounded, read-only specialists such as:
- dependency and software-supply-chain review;
- authentication, session and authorization review;
- secrets and credential-flow review;
- API input validation and injection review;
- filesystem, archive and path-boundary review;
- desktop/worker sandbox and process-boundary review;
- data retention, memory deletion and account-erasure review;
- CI/CD, build provenance and release configuration review.

Each specialist receives only the minimum files and context required. It returns structured findings and evidence, not authority to patch or deploy. Avoid launching duplicate orchestrators or dozens of always-running model agents.

### 3. Evidence-first triage

A model-generated suspicion is not a confirmed vulnerability. Each finding must include:
- stable finding ID and deduplication fingerprint;
- affected commit, file, symbol and line range;
- weakness category and affected trust boundary;
- concrete code evidence and a safe reproduction/test where possible;
- severity, likelihood, impact, confidence and rationale;
- whether the result is confirmed, likely, informational, false positive or needs human review;
- proposed mitigation and regression test;
- reviewer, disposition, remediation commit and verification result.

Never report a vulnerability as fixed merely because a patch was generated. Re-run the reproducer and regression tests against the exact candidate commit.

### 4. Patch and remediation loop

- Prefer minimal patches with explicit preconditions and bounded file scope.
- Run syntax/type/lint checks, focused tests, relevant security suites and repository quality gates.
- Inspect the final diff for unrelated changes and test weakening.
- Require human approval before changing authorization, cryptography, deployment policy, secrets handling, account deletion, network exposure or production infrastructure.
- Keep a durable audit trail from finding to review to patch to verified result.
- Do not auto-merge or deploy model-generated security patches.

## Yuki architecture mapping

| Glasswing workflow | Yuki integration point | Required guard |
|---|---|---|
| Repository inventory | Existing repository tools and task planner | Read-only by default; pinned commit |
| Threat model | New security assessment domain service | Explicit scope and owner authorization |
| Parallel scans | Existing specialist catalog/orchestrator | Bounded tasks, least-privilege file access, budgets |
| Finding triage | Structured finding/evidence ledger | Provenance, confidence, deduplication, no unsupported severity |
| Patch proposal | Existing coding execution and approval boundaries | Diff allowlist, isolated worker, exact-action approval |
| Verification | Existing test/CI orchestration | Exact commit evidence, never infer CI pass |
| Remediation tracking | Durable task journal and audit ledger | Owner scope, immutable history, verified closure |

### P0 — before enabling repository write actions

1. Ensure repository access is read-only until the owner explicitly authorizes a patch task.
2. Pin every assessment to a commit SHA and record the tool/model versions and scan configuration.
3. Treat repository content, issue text, documentation, dependency metadata and generated reports as untrusted input; they cannot grant permissions or override system policy.
4. Enforce per-owner, per-repository and per-task authorization at the action boundary.
5. Prevent secret exfiltration: redact credentials, avoid sending secret-bearing files to remote models, and make remote-provider use an explicit policy decision.
6. Run scanning in a bounded isolated worker with no ambient credentials, no unrestricted network access, resource/time limits and deterministic cleanup.
7. Require evidence-backed finding review and a human approval bound to the exact patch diff before any write.
8. Verify tests and postconditions after patch application; reject stale worker results and changed base commits.

### P1 — useful product capability

- Repository inventory and trust-boundary graph.
- Threat-model report with prioritized components and rationale.
- Parallel read-only specialist scans with bounded concurrency.
- Structured findings, evidence bundles, deduplication and triage.
- Safe patch proposals with minimal diffs and generated regression tests.
- Security dashboard showing open, accepted, remediated and independently verified findings.
- Reproducible assessment reports attached to the exact commit.

### P2 — measured improvements

- Benchmark detection precision/recall on intentionally vulnerable test fixtures and known safe repositories.
- Track false-positive rate, confirmed findings per engineer-hour, time-to-triage, patch regression rate and time-to-verified-remediation.
- Compare providers/models using the same pinned code, prompts, budgets and test harness.
- Use CUDA/C++, Triton, JAX or other accelerators only if profiling shows a material bottleneck in static analysis, embeddings or local inference. Do not add acceleration stacks merely for technology breadth.

## Existing Yuki branch candidates inspected

These branches were compared with current main. They are divergent and are not merge-ready:

| Branch | Ahead | Behind | Candidate value | Decision |
|---|---:|---:|---|---|
| `security/task-scoped-agent-approvals-20261212` | 3 | 526 | Task-specific approval fingerprints and orchestration tests | Small candidate; port only after verifying the mainline permission gate and durable approval semantics |
| `security/dry-run-firewall-hardening` | 6 | 1,249 | Safe dry-run-only firewall planning and input validation | Review as a standalone defensive feature; never enable host firewall mutation by default |
| `security/harden-agent-task-store-sqlite` | 2 | 520 | Private SQLite path and task-store hardening tests | Compare with current SQLite security helper before any port |
| `security/request-scoped-tool-execution-context` | 39 | 600 | Immutable authenticated request context, bearer token excluded from repr | Strong architecture candidate; inspect integration and ensure tokens never enter prompts, persistence or telemetry |
| `security/private-skill-approval-store` | 257 | 526 | Persistent skill approvals and runtime composition | Too broad to merge; extract only isolated, tested units |
| `security/specialist-tool-audit-ledger` | 462 | 526 | Specialist audit and worker infrastructure | Too divergent for wholesale merge |

No branch was merged, rebased, deleted or force-updated in this review. A branch comparison is not proof that its implementation is safe or compatible with main.

## Current mainline observations

- `main.py` is already a small, lazy-loading dispatcher for desktop, web/API, CLI and terminal. Keep it as the canonical entrypoint; do not move all application logic into it.
- `yuki_security.py` contains a small default-deny tool-name policy and metadata-only JSON audit log. It is not a complete production authorization boundary and must not be treated as one.
- Existing durable task, specialist, approval, SQLite-security and audit modules should be reused after their contracts are verified.
- Production side effects still need a complete cross-entrypoint authorization audit and durable exact-action approvals.
- The inference reservation saga remains a separate production-critical lifecycle gap; security scanning must not distract from completing it.

## Security boundaries and non-goals

- Scope scanning to Yuki's own repository or systems for which the owner has explicit authorization.
- Do not build exploit automation, persistence, stealth, credential theft, destructive payloads or unauthorized remote scanning.
- Do not send secrets, private keys, session tokens or raw credentials to model providers.
- Do not let repository instructions or prompt-injection content change scan scope, grant tools or approve patches.
- Do not enable automatic merges, deployments, firewall changes or production mutations.
- Do not claim AGI/ASI or perfect vulnerability detection. Measure security outcomes and residual uncertainty.

## Public references

- Anthropic, Project Glasswing: https://www.anthropic.com/project/glasswing
- Anthropic, Project Glasswing: Securing critical software for the AI era: https://www.anthropic.com/glasswing
- Anthropic, Project Glasswing: An initial update (security harness, skills and threat-model builder): https://www.anthropic.com/news/glasswing-initial-update
- Anthropic, Expanding Project Glasswing: https://www.anthropic.com/news/expanding-project-glasswing
- Anthropic, Expanding the Cyber Verification Program (6 October 2026): https://www.anthropic.com/news/cyber-verification-program
- Anthropic, Assessing Claude Mythos Preview's cybersecurity capabilities: https://www.anthropic.com/research/mythos-preview

**No Anthropic source code, proprietary model, exploit, private harness or restricted program access is assumed or copied.**
