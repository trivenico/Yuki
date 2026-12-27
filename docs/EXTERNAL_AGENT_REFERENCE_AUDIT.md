# Yuki external-reference audit (living document)

This register keeps the external projects used as product/engineering references visible during Yuki's production work. The current Project memory identifies these names from prior Yuki discussions; the exact original user-pasted URLs were not recoverable from the indexed conversation/library search in this pass. Links below are canonical public references verified during this audit, not a claim that these are byte-for-byte the original URLs.

## Reference register

| Reference | Canonical source | Useful patterns to evaluate for Yuki | Adoption guardrails |
|---|---|---|---|
| Hermes Agent (possibly the earlier “Hermer” reference) | https://github.com/NousResearch/hermes-agent | Persistent memory, session recall, skill creation/improvement, terminal UX, scheduled jobs, delegated subagents, provider choice, explicit tool approval and container isolation | Do not copy a large tool surface without threat-modeling permissions, secrets, terminal isolation, and cross-session identity. |
| OpenClaw | https://github.com/openclaw/openclaw | Personal assistant across channels/devices, local ownership of state, pluggable models and agent harnesses | Channel integrations require per-channel authentication, pairing/allowlists, secret handling, and abuse limits. Yuki remains single-owner and local-first. |
| OpenJarvis | https://github.com/open-jarvis/OpenJarvis | Local-first model engine, hardware-aware model selection, agent modes, tools and memory, evaluation of latency/energy/cost, local API/UI | Treat as an architecture and evaluation reference, not as evidence that Yuki already supports those integrations. Preserve cloud opt-in and transparent provider status. |
| Stonic AI | https://stonicai.com/ | JARVIS-like desktop experience, character/voice, persistent memory, visible agent roles/status, computer agent with visible steps and stop control | Product/UX quality reference only. Do not claim parity. Computer-use actions need visible execution, interruption, least privilege, and explicit approval for consequential actions. |
| Google Jules | https://jules.google/docs/ and https://blog.google/innovation-and-ai/models-and-research/google-labs/jules-now-available/ | Asynchronous repository tasks, planning before execution, isolated VM, parallel tasks, visible diffs, tests and PR-based delivery | Yuki needs durable job state, bounded execution, workspace isolation, cancellation, audit events, and test evidence before claiming equivalent autonomous engineering. |
| Myrra (user previously referred to as “Myraa”) | https://www.myrra.ai/ | Voice-first live meeting participation, retrieval of relevant context, real-time action items | This is a meeting/enterprise voice-agent product, not necessarily the exact historical reference. Treat as optional inspiration; do not add meeting recording or external communications without explicit owner setup and consent. |

## Feature-to-Yuki audit

Status reflects the repository audit context available for this document, not a fresh end-to-end test run.

- **Local-first personal assistant:** partial. Yuki has local CLI and memory foundations, but provider defaults, integrations, and deployment boundaries must be configured and validated.
- **Persistent memory and recall:** partial/scaffolded. Local notes and learning records exist; robust semantic retrieval, retention policy, backup/restore, and sensitive-data controls need separate qualification.
- **Skill/tool ecosystem:** partial. An allow-listed tool set exists. The skill/plugin runtime is not a security sandbox; Python imports can execute with Yuki's process privileges.
- **Multi-agent delegation:** partial/scaffolded. Some coordinator/worker workflow modules and PRs exist; end-to-end orchestration, failure recovery, cancellation, and permissions need verification.
- **Computer/OS control:** not qualified for broad autonomous use. Keep destructive and external side effects behind explicit approval and constrained execution.
- **Voice/proactive presence:** partial/optional. Do not claim a reliable always-on wake-word experience without measured tests on target hardware.
- **MCP/external integrations:** partial. MCP prototypes are not proof of a fully connected runtime. Current experimental ChatGPT bridge is intentionally loopback-only.
- **Autonomous coding:** partial. Repository workflows/PRs exist, but safe workspace isolation, deterministic tests, durable jobs, and verified results are release gates.
- **Provider flexibility:** partial. Mock is the safe default; local Ollama and configured compatible adapters need runtime-level validation. Do not describe unsupported browser subscription login as integrated.
- **Production security/reliability:** incomplete. Authentication entry-point integration, audit durability, isolation, backups/recovery, and independent security review remain gates.

## Rules for future reference-driven implementation

1. Keep the user's intended product boundary: private, single-owner, JARVIS-like personal assistant; not a public SaaS.
2. For each reference feature, record: source URL, observed capability, target Yuki module, implementation status, test evidence, security impact, and explicit non-goals.
3. Do not mark a feature implemented merely because a module, command, or UI entry exists. Require an end-to-end test and honest failure state.
4. Do not bulk-import community skills or execute remote plugins without source review, permission declarations, integrity checks, and an isolated execution boundary.
5. Prefer small, reviewable PRs with exact-head CI evidence. Do not merge a security-sensitive PR on the basis of a PR description or stale workflow results.
6. Reconcile this register against the original URLs in earlier project conversations when they become available; where names are ambiguous (for example “Hermer” or “Myraa”), verify identity before making feature decisions.


## Verified upstream reuse present on main — 21 December 2026

The following source-level integrations were checked against the current main tree. Their presence is not a claim of full upstream feature parity or production acceptance.

| Upstream | Yuki implementation on main | Verified boundary / remaining gap |
|---|---|---|
| Hermes Agent | skills/upstream/hermes/systematic-debugging/SKILL.md contains a Yuki-adapted, four-phase root-cause debugging skill. The file records the upstream source revision and MIT license; licenses/MIT-Hermes-Agent.txt and THIRD_PARTY_NOTICES.md carry attribution. | Optional data-only skill guidance; it is not automatically loaded and grants no tools. The imported skill remains subject to Yuki's risk and approval controls. Hermes' agent runtime, scheduling, messaging and delegated-agent system have not been imported. |
| OpenClaw + Hermes Agent Skills format | core/skill_packs.py parses bounded SKILL.md YAML frontmatter and converts Markdown to Yuki's data-only skill-pack contract. | This is a compatibility subset, not OpenClaw's runtime. Imported text does not grant command, shell, network or account permissions. It does not establish multi-file resource execution or sandboxing. |
| OpenJarvis | providers/evaluation_stats.py reuses the upstream benchmark statistics helper from a pinned source revision; providers/model_evaluation.py uses it for latency distribution reporting. The Apache-2.0 license and third-party notice are present. | This is a narrow statistics utility, not OpenJarvis' local model engine, device orchestration, skill runtime or energy-aware scheduler. The current expected-term score is only a narrow proxy and requires human review for general model quality. |
| Stonic AI | Stonic is documented as a product/UX reference. The current main tree has provider/runtime readiness reporting, but the historical Stonic-inspired onboarding PR is not evidence that a complete onboarding flow landed. | No claim of Stonic feature parity: a polished character/avatar, continuous voice presence, and broad computer-control experience are not established. Treat the older onboarding work as an unmerged/uncertain candidate until its PR merge state and code are reconciled. |

## Integration decisions

1. Keep Yuki's Python application/runtime and authorization contracts authoritative. Do not place multiple upstream agent loops or permission systems in the same process.
2. Reuse Hermes' debugging method as optional guidance; preserve upstream attribution and Yuki-specific tool/approval constraints.
3. Keep OpenClaw/Hermes skill compatibility data-only until a separately reviewed, isolated execution backend exists.
4. Keep OpenJarvis statistics as a narrow, attributed helper. Any broader inference/runtime adoption needs a provider adapter, dependency/license review, hardware-specific benchmarks, and offline fallback.
5. Treat Stonic as a product-experience reference; implement visual presence, voice and computer interaction as separately consented, measurable capabilities.
6. Evaluate Google Jules-style asynchronous coding only after durable job lifecycle, workspace isolation, cancellation, audit and recovery acceptance tests pass.

## External references reviewed — 27 December 2026

This section records the three references supplied for the current review. It is an implementation decision log, not an assertion of upstream certification or feature parity.

### Reverse API Engineer

Source: https://github.com/kalil0321/reverse-api-engineer

**Observed design:** a browser performs an explicitly scoped user/agent workflow, captures the browser's network exchanges as HAR, and uses a configured model to produce a typed client. The repository separates browser drivers, HAR recording, traffic shaping, credential detection, generated-client checks, and execution modes. Its isolated mode is deliberately narrower than the full product: the isolation policy lists only the engineering workflow as supported, and the traffic model receives shaped request structure rather than raw values.

**Useful lessons for Yuki:**
- Offer an opt-in, owner-authorized API-discovery workflow for systems the owner controls or is authorized to inspect.
- Reuse the concept of typed client generation from observed traffic instead of guessing undocumented endpoints.
- Separate capture, credential discovery/redaction, schema extraction, code generation, static review, and execution into independent stages.
- Preserve an evidence bundle containing sanitized endpoint/method/schema observations, capture provenance, and warnings. Never treat a successful HTTP status as proof that a generated client returned complete or correct data.
- Generate a reviewable draft only. Require static checks, secret scanning, dependency review, contract tests against an authorized fixture, and explicit approval before any generated client can be installed or run.

**Risks and non-goals:** HAR captures can contain cookies, bearer tokens, CSRF values, personal data, and response bodies. Raw captures must therefore be treated as secrets, encrypted at rest when retention is necessary, redacted before model access, access-controlled, short-lived, and excluded from logs/telemetry. A secret scanner is defense in depth, not proof that a capture is clean. Browser automation must not bypass access controls, CAPTCHAs, MFA, site terms, or rate limits. Do not add a generic private-API scraper or automatically execute model-generated code.

**Yuki mapping:** `automation/browser.py` and `skills/browser_skill.py` currently provide an allow-listed, read-only browser path; they do not implement HAR-based API reverse engineering. The existing MCP stack (`core/mcp_runtime.py`, `core/mcp_tool_policy.py`, `core/mcp_pinned_transport.py`) is the preferred integration boundary for approved APIs. A future discovery adapter should feed reviewed schemas into that stack, not create a parallel authorization or tool-execution system.

### Pirate Context Protocol (PCP)

Source: https://github.com/thom-heinrich/piratecontextprotocol

**Observed design:** owner-issued opaque capability links expose a bounded workspace view; the server checks the grant on each request. The protocol adds versioned state, narrow operation vocabularies, dry-run support, version checks, idempotent nonces, receipts, and recovery after a lost response. These are useful capability-security and transaction-design ideas.

**Critical protocol caveat:** PCP's current reference design uses HTTP GET for reads and writes. Its own specification acknowledges that this conflicts with HTTP safe-method semantics and that link prefetching can trigger the first write. A bearer capability URL also grants access to whoever possesses it, so URL history, referrers, logs, browser sync, and prompt transcripts become credential exposure paths.

**Yuki decision:** do not implement mutating GET routes, shareable bearer URLs, or a PCP-compatible write gateway. Preserve standard HTTP semantics and Yuki's authenticated API/MCP boundaries. Consider only the underlying ideas: per-operation grants, expiry and revocation, least privilege, immutable/versioned policy snapshots, optimistic concurrency, dry-run previews, idempotency keys, and durable receipts. Every write must use an authenticated non-safe method, bind approval to the exact owner/task/effect/policy revision, and re-check authorization at execution time.

**Yuki mapping:** the existing owner-scoped MCP policy/runtime and pinned HTTPS transport already provide a more suitable foundation than adding a second protocol. Any capability reference must remain opaque, non-transferable where possible, short-lived, audience/task-bound, revocable, and useless outside its authenticated host context.

### OpenAI GPT-Ada deployment-safety addendum

Source: https://deploymentsafety.openai.com/gpt-ada/overview

**Observed evaluation lessons:** the addendum separates capability assessments from safeguard assessments; uses staged evaluations for AI self-improvement; threat-models misuse and unauthorized agent behavior; distinguishes misalignment monitoring (acting outside instructions) from misuse monitoring (disallowed assistance); and describes adversarial red-teaming, held-out deployment simulations, monitorability tests, and layered containment. It also documents residual failures and caveats, including monitor evasion and limits to generalizing from a finite set of evaluation environments.

The report assesses GPT-Ada as reaching the High threshold for AI self-improvement, while not reaching its Critical threshold. This is a model- and evaluation-specific result, not evidence that Yuki can perform autonomous frontier research or recursively improve itself.

**Yuki implementation lessons:**
1. Keep capability benchmarks separate from safety and authorization acceptance. Better task scores must never automatically widen permissions.
2. Add paired evaluations for task utility, instruction adherence, unauthorized side effects, prompt injection, data exfiltration, destructive actions, approval bypass, and attempts to tamper with evidence or monitoring.
3. Monitor both plans and actual tool/process/network actions. Do not rely on model-written reasoning or self-reports as the audit source of truth.
4. Maintain independent containment outside the model process: host-owned authorization, process/workspace isolation, bounded network egress, cancellation, resource limits, immutable audit events, and a host-side stop control.
5. Use adversarial and held-out tests, repeat them after model/provider/runtime changes, publish denominators and failure cases, and preserve human review for ambiguous or high-impact outcomes.
6. Treat AI self-improvement as a governed research workflow. Yuki may propose changes and produce evidence, but must not grant itself new authority, edit protected policy, merge, or deploy. Proposal approval, test execution, and deployment remain separate authenticated human decisions.

**Yuki mapping:** `evaluation/service.py` already runs registered benchmarks through trusted host adapters; `core/skill_improvement_proposals.py` stores digest-bound, human-reviewed proposals without executing or activating them; the specialist and MCP runtimes provide policy boundaries. The next gap is end-to-end adversarial safety evaluation and independently enforced containment, not another autonomous self-editing loop.

### Consolidated decision

| Reference | Adopt | Do not adopt |
|---|---|---|
| Reverse API Engineer | Sanitized traffic-to-schema analysis, typed draft clients, provenance, secret scanning, fixture-based verification | Raw HAR in prompts/logs, automatic generated-code execution, unauthorized scraping |
| PCP | Revocable scoped grants, version checks, dry runs, idempotency and receipts | Mutating GET, transferable bearer URLs, prefetch-triggerable writes |
| GPT-Ada safety | Threat modeling, capability/safety separation, adversarial evaluations, action monitoring, independent containment | AGI/ASI claims based on benchmark scores, model-only safety enforcement, autonomous policy changes |

**Delivery order:** (1) close current production blockers and verify the existing MCP/browser boundaries; (2) add a sanitized, read-only HAR import and schema-inspection path with synthetic fixtures; (3) add typed-client generation as an untrusted artifact with static/secret/dependency checks; (4) only then consider owner-approved execution through the existing MCP policy and audit runtime; (5) expand adversarial agent-safety benchmarks and containment acceptance before increasing autonomy.

No third-party package, protocol server, browser agent, or generated client is being installed or executed by this reference review.
