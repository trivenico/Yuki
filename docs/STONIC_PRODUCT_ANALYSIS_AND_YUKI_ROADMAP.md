# Stonic AI product analysis and Yuki implementation plan

**Reviewed:** 2026-12-04  
**Reference:** https://stonicai.com/  
**Purpose:** Product and architecture learning, not a source-code reuse proposal.

## Executive assessment

Stonic's public positioning is a Windows-first personal AI character: voice, personality, memory, everyday PC assistance, push-to-talk, a floating desktop presence, proactive personalized daily picks, and phone-to-PC continuity. Its public release notes also describe a computer agent with visible step-by-step activity and a Stop control, and an agent/skills system. Stonic's FAQ distinguishes this companion experience from a business-workflow automation platform.

Yuki should learn from the interaction design and operational patterns while preserving its broader ambition: a JARVIS-style personal operating system with durable task orchestration, specialist delegation, knowledge, integrations, controlled learning and local/OCI deployment.

This review is based on public product pages, terms, release notes and product descriptions. It does not establish that Stonic's implementation is open source. Do not copy proprietary source, UI assets, branding, prompts or other protected materials. Reimplement only independently designed, generic product patterns.

## What is worth learning

| Stonic pattern | Why it works | Yuki direction |
|---|---|---|
| One recognizable assistant identity | Voice, memory, skills and character feel coherent | One JARVIS identity and shared context across desktop, web and remote clients |
| Push-to-talk and floating control | Fast access without requiring a full app switch | Keep explicit press-to-talk; add optional configurable global hotkey and compact desktop control |
| Visible computer-agent progress | Users can see what the assistant is doing and stop it | One live activity surface for plans, current step, agent owner, approvals, elapsed time and Stop/Cancel |
| Plan → act → observe → verify | A tool call is not proof that the desired result happened | Require evidence-backed postcondition checks before a task is reported complete |
| Shared memory across modes | The assistant does not repeatedly ask for the same context | A single policy-governed memory service shared by chat, voice, agents and reminders |
| Proactive daily picks | The assistant can bring useful context instead of waiting for prompts | Opt-in JARVIS briefing built from selected interests, approved sources and user goals |
| Cross-device continuity | Work can move between PC and phone | Secure paired remote client with resumable conversations and task status |
| Clear usage and provider controls | Users understand limits and why a feature stopped | Surface provider/model, local-vs-cloud routing, budgets, limits and actionable errors |

## What Yuki already has

Avoid duplicating existing foundations:

- Desktop voice already uses explicit microphone permission and press-to-speak capture; background listening is not enabled by default.
- Conversation, task, workflow and specialist-agent foundations exist.
- The specialist coordinator supports capability routing, dependency-aware plans, durable state and approval gates.
- Specialist workers use bounded handlers, worker leases, task approval and allow-listed workflow names.
- The JARVIS cockpit and authenticated task activity are in the current draft PR stack.
- Learning is being built as consent-aware, advisory and owner-controlled. It is not autonomous weight training or self-activation.

These are foundations, not proof that the complete end-to-end product experience is already wired.

## Implementation priorities

### P0 — Close the JARVIS delegation feedback loop

Extend the current bounded delegation loop and cockpit into one observable task lifecycle:

1. JARVIS turns the user's intent into a typed plan with acceptance criteria, dependencies, risk, budget and deadline.
2. The coordinator assigns only declared capabilities to registered specialists.
3. Each worker receives the minimum task context and permissions.
4. The worker reports structured output, evidence references and execution state.
5. A verifier checks explicit postconditions and evidence; task state marked succeeded alone is not proof that the user's goal was achieved.
6. JARVIS reconciles results, retries only bounded retryable failures, escalates conflicts, and produces a final report.
7. The owner can inspect, pause, cancel or approve at every relevant boundary.

**Important:** the current DelegationLoop is a bounded orchestration primitive. It is not yet a continuous daemon, universal planner, verifier or desktop computer-use engine. Do not label those capabilities shipped until integrated and tested.

### P1 — Unified memory and identity

- Reuse the existing memory/knowledge foundations rather than creating a second memory store.
- Provide one memory policy and retrieval interface for chat, voice, specialist tasks and remote sessions.
- Show when memory is read, proposed, saved, edited or deleted.
- Support pinning, correction, expiry, export and deletion with explicit owner controls.
- Keep learning consent separate from memory retention and model-training consent.
- Keep sensitive content out of aggregate learning signals.

### P1 — JARVIS desktop presence

- Retain current explicit microphone permission and press-to-talk behavior.
- Add a configurable global hotkey only after checking OS-specific permission, collision, lifecycle and teardown behavior.
- Add a compact, non-obstructive floating control with mic state, current task state and a visible Stop action.
- Keep the microphone closed unless the user explicitly starts a permitted capture mode.
- Show an activity overlay for computer actions, including the current step, target application, approval state and cancellation control.
- Ensure cancellation propagates through the task runtime and worker; an in-flight provider call may need bounded cooperative cancellation.

### P2 — Proactive awareness and daily briefing

Build an opt-in scheduled briefing, not always-on surveillance:

- User chooses interests, goals, sources and delivery schedule.
- A bounded worker reads only approved memory summaries and configured public sources.
- Generate a small number of useful, cited items with a clear reason each is relevant.
- Show source, timestamp, why it was selected and an action to dismiss or discuss.
- No screen, microphone, camera, location or application monitoring by default.
- Pause, quiet hours, per-source controls and deletion are mandatory.

### P2 — Secure remote continuity

- Pair phone and PC with short-lived, revocable credentials and device-specific authorization.
- Use authenticated encrypted transport; never expose the local agent/task server to the LAN or public internet without a hardened gateway.
- Share task status and conversation references, not unrestricted remote desktop access.
- Require fresh approval for high-impact actions from the remote client.
- Support revocation, device inventory, session expiry and audit history.

### P3 — Capability and skill evolution

- Generate data-only skill proposals from approved aggregate evidence.
- Validate skill manifests using the existing skill-pack parser and metadata allow-list.
- Keep proposal, validation, owner approval, registration and invocation approval as separate transitions.
- Never auto-run imported instructions, install executable code or grant permissions.
- Require versioned candidates, digest verification, isolated tests, rollback evidence and audit records.

## Architecture contract

JARVIS is the executive coordinator and single user-facing identity. Specialist agents are temporary, bounded workers. The task runtime is the durable source of execution state. The policy/approval layer is the authority for side effects. Memory and knowledge are shared services governed by explicit access policy. Desktop, web and mobile are clients of the same authenticated task and conversation contracts.

The computer-control loop is:

`Intent → Plan → Authorize → Act → Observe → Verify → Report`

A failed verification returns to bounded replanning or escalation. It must not silently convert a failed action into success. Tool output, screenshots, browser content and specialist responses are untrusted evidence, not authorization.

## Acceptance criteria

- A user can inspect the complete plan and each specialist's state in the JARVIS cockpit.
- Every specialist task is linked to an authorized actor, plan, capability, permission set and bounded budget.
- A user can cancel a plan and prevent new claims; in-flight operations expose their cancellation limitations.
- A task is reported complete only after its declared postconditions are verified or explicitly marked unverified.
- Specialist outputs retain provenance and are treated as untrusted until validated.
- Voice capture remains explicit and visibly indicated.
- Memory access and changes are auditable and owner-controlled.
- Proactive briefings are opt-in, source-backed and quiet-hour aware.
- Remote pairing is revocable and does not expose local execution services.
- Local PC and OCI deployments use the same task contracts with separate credentials and data boundaries.

## Sources reviewed

- Stonic AI official product page: https://stonicai.com/
- Stonic AI changelog: https://stonicai.com/changelog/
- Stonic AI releases: https://stonicai.com/releases
- Stonic AI terms: https://stonicai.com/terms/
- Stonic public product/control-loop description: https://stonicai.vercel.app/product
- Stonic public capability overview: https://stonicai.vercel.app/capabilities

Public marketing and changelog statements describe vendor-reported capabilities; they are not an independent security or performance audit.