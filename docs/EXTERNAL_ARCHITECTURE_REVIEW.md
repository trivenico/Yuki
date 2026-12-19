# External architecture review: reverse-skill and OpenBot

**Review date:** 14 December 2026  
**Scope:** Public repository documentation and selected source/configuration files. This is an architectural review, not a security audit of either upstream project.

## Executive decision

Yuki should adopt selected patterns, not either repository wholesale:

- From **reverse-skill**: deterministic routing from one structured source of truth, bounded platform-neutral skill metadata, explicit tool discovery, repeatable task workflows, regression fixtures, and evidence-to-finding traceability.
- From **OpenBot**: centralized server-side action authorization, explicit per-agent grants, approval scopes, durable audit, owner-scoped scheduled work, typed agent handoffs, API compatibility discipline, and separation between the control plane and isolated execution workers.
- Keep Yuki's Python implementation, existing skill contracts, provider abstractions, local-first behavior and current application entrypoints. Do not import either project's runtime stack.

## What was reviewed

### reverse-skill

Repository: https://github.com/zhaoxuya520/reverse-skill

Reviewed README, AI bootstrap instructions, global rules, routing configuration and evidence workflow.

Observed design:
- `skills/config/routing.json` is the routing single source of truth; scripts and generated routing docs consume it.
- Route rules select a primary skill by task signals and priority.
- A cross-platform tool index separates discovered tool availability from skill instructions.
- The workflow separates read-only preflight, explicit consent, target scope authorization, action, evidence capture and report review.
- Regression scripts cover routing behavior and routing/document coherence.
- Evidence, findings and paths are linked; artifact hashes support fixity checks.

Yuki adoption:
- **Implemented in this branch:** a bounded, versioned JSON route map and deterministic advisory `SkillRouter`; the CLI exposes `yuki skills route ...`.
- **Safety property:** routing only recommends names. It does not import, invoke or grant any skill. Existing Yuki permission and approval gates remain authoritative.
- **Next:** add a checked-in route benchmark corpus and verify route-to-registry coherence in CI; add tool discovery as a read-only inventory that never auto-installs dependencies.
- **Later:** connect task evidence and artifact hashes to Yuki's durable task/audit records, not just free-form Markdown.

License note: the upstream repository identifies its primary package as MIT, but documents separately licensed bundled/submodule content (including GPLv3/AGPL components) and third-party tool licenses. Yuki must not copy bundled skill text, scripts, submodules or dependencies without a per-component license and provenance review.

### OpenBot

Repository: https://github.com/CopilotKit/OpenBot

Reviewed README, architecture, approvals, routines and automatic-learning documentation.

Observed design:
- The server gateway is the action boundary; the browser/computer is not trusted to decide policy.
- Tool calls are authorized against current policy, audited, and only then forwarded.
- The architecture separates API/control plane, agent harness, computer runtime and durable database.
- Agent-to-agent handoff is typed and constrained by caller visibility, owner identity, per-agent grants and maximum chain depth.
- Approval scopes distinguish one action, one conversation and persistent per-agent rules; stricter administrator policy wins.
- Routine execution retains the owner's authority and is auditable as a scheduled initiator.
- Schedules deliberately skip missed windows rather than replaying a burst after downtime; retry behavior is separately bounded.
- API and database compatibility are treated as release contracts.
- Automatic learning has explicit collection, sharing, review and publication boundaries.

Yuki adoption:
- **Already present in Yuki:** guarded tool protocols, authenticated request-scoped capability composition, persistent approvals, specialist manifest catalog, digest-pinned activation, authority ceilings, durable task state, provider-health gating, supervised workers and audit foundations.
- **Next:** make the action gateway the only route for every hosted/local tool execution; add explicit initiator provenance (interactive, scheduled, delegated, recovery) to durable task/audit events; enforce owner visibility and bounded depth before agent handoff.
- **Next:** add durable, owner-scoped routine scheduling with idempotency keys, bounded catch-up/skip policy, cancellation and audit. Do not add unattended execution until the same authorization and approval policy used by interactive runs is enforced.
- **Later:** introduce versioned API contracts and migration compatibility checks before expanding public endpoints.
- **Later:** implement learning only with explicit opt-in, data minimization, owner isolation, review-before-publish and revocation of learned guidance.

License note: OpenBot's root repository is MIT licensed. Any code reuse still requires preserving its license/notice and checking dependencies and separately licensed assets. This integration round uses architectural patterns only; it does not copy OpenBot source.

## Implementation delivered in this review round

| Area | Change | Boundary |
|---|---|---|
| Skill routing | `skills/routing.py` | Deterministic, bounded, advisory only |
| Route catalog | `skills/routes.json` | Versioned single source of truth |
| CLI | `yuki skills route <task>` | Reports suggestions; no invocation |
| Packaging | `pyproject.toml` | Includes route catalog in built wheel |
| Tests | `tests/test_skill_routing.py`, `tests/test_yuki_cli.py` | Ranking, filters, malformed config and no-execution behavior |
| Activation timestamps | `automation/agent_activation.py` | Rollback/deactivation now reject naive datetimes, consistent with activation |
| Regression tests | `tests/test_agent_activation.py` | Naive rollback/deactivation timestamps rejected |

## Deliberately not imported or enabled

- No external shell/bootstrap script execution or automatic dependency installation.
- No reverse-engineering, penetration-testing, exploit-development or malware toolchains are added by this review.
- No browser/computer automation execution is enabled.
- No cross-agent message tool or unattended routine scheduler is enabled by this review.
- No automatic learning or training on user conversations is enabled.
- No new permissions are granted by route recommendations or manifest approval alone.

## Next integration order

1. Route-map/registry coherence and routing regression benchmark in CI.
2. One server-side action gateway for all skill/tool invocation surfaces.
3. Durable initiator provenance, owner-scoped handoff and bounded delegation depth.
4. Routine scheduler with idempotency, bounded missed-window behavior and cancellation.
5. Versioned API/database compatibility gates.
6. Explicitly consented learning pipeline with human publication and revocation.

## Release caveats

The route recommender is not semantic intent understanding and should be treated as a transparent heuristic. It can return false positives or no result. It must never be used as an authorization decision. All new tests are committed but were not executed in this integration environment. Production readiness remains blocked by the outstanding release gates in `docs/RELEASE_READINESS.md`.
