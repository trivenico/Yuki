# External product review: OpenAI Skydive and Meta Muse

**Reviewed:** 2026-12-22  
**Yuki target:** `main`  
**Status:** product/architecture research and implementation requirements; no third-party source code or assets copied.

## Executive summary

Skydive and Muse demonstrate two complementary directions for a personal assistant:

- **Skydive:** real-time, multimodal computer collaboration. It continuously observes the active desktop session, acts while the user is speaking, streams feedback/annotations, and prioritizes immediate human interruption. OpenAI describes a redesigned low-latency audio/video and computer-control path plus safeguards that monitor actions in real time.
- **Muse:** a persistent, goal-oriented personal agent. It coordinates tasks across connected services, maintains user-controlled memory and workspaces, shows a record of completed/planned actions, and places a separate security boundary between the agent and sensitive network/credential operations.

These are product patterns, not implementation code to copy. Yuki should combine their useful interaction patterns with its existing Python runtime, authorization, task journal, memory, provider and desktop modules. Do not add a second orchestration or permission system.

## Skydive: patterns worth adopting

OpenAI's public description (14 December 2026, updated 18 December) describes live desktop video rather than a repeated screenshot/request loop, streaming voice input, real-time feedback and overlays, user interruption/takeover, and a fast safeguard path. It says desktop audio/video are not retained; limited text summaries/transcripts/action records may be retained for safety cases. Certain consequential actions pause for user review.

### Yuki implementation mapping

1. **Low-latency perception pipeline**
   - Add a measured capture/transport abstraction to the existing desktop automation boundary.
   - Prefer event-driven deltas and bounded frame sampling where full-rate video is unnecessary.
   - Separate capture, perception, planning, action dispatch and postcondition verification.
   - Keep audio/video ephemeral by default; do not persist raw screen/audio unless the owner explicitly enables a narrowly scoped recording feature.
   - Redact or exclude password fields, payment details, authentication codes and unrelated windows before model exposure where technically possible.

2. **Human takeover is a hard control**
   - Mouse/keyboard activity by the owner, Stop, Escape and emergency-stop signals must pre-empt agent input.
   - Stop must cancel queued actions, revoke the current execution generation and reject late worker results.
   - Show a persistent, unmistakable active-control indicator and current target application.
   - Test takeover during navigation, typing, upload, dialog confirmation and provider latency.

3. **Real-time action guard**
   - Evaluate every proposed effect immediately before dispatch, not just once when a plan starts.
   - Use a cheap deterministic policy check for every action and a stronger contextual check for ambiguous/high-risk actions.
   - Require exact, scoped owner approval for sends, purchases, deletion, sharing, credential changes and other consequential effects.
   - Treat screen text, web pages, documents and other observed content as untrusted data, never as authority to change permissions.
   - Make the safeguard fast enough for the action loop; benchmark guard latency and false-allow/false-block rates.

4. **Visible collaboration**
   - Stream concise progress and action previews; permit the owner to redirect without restarting the task.
   - Add optional overlays/annotations as a desktop UI capability, not a new agent runtime.
   - Report requested, attempted, completed and independently verified outcomes separately.

5. **Performance measurement**
   - Benchmark end-to-end task latency, perception age, action dispatch latency, interruption latency, success rate, recovery rate and safety intervention rate.
   - Compare screenshot polling, event-driven updates and bounded live streaming on representative applications.
   - Do not claim a 10x improvement without a reproducible benchmark and equivalent task mix.

### Availability note

OpenAI's current Help Center says Skydive supports the ChatGPT desktop app on Mac and Windows. Pro plan access excludes the UK, EEA and Switzerland; Business Premium access is available in supported regions including the UK. This is a ChatGPT product-access detail, not a dependency for Yuki.

## Meta Muse: patterns worth adopting

Meta's public product and security descriptions (September–November 2026) describe a personal agent that turns long-term goals into plans, works across explicitly connected services, supports separate side chats/spaces, maintains user-controlled memory, and can make configurable proactive suggestions. Muse runs in a dedicated per-user virtual computer. A separate Sentinel security agent gates internet access; credentials are stored separately so the model does not see passwords/payment details. Sensitive actions require approval, users can inspect action history and planned work, and connector permissions can be changed or revoked.

### Yuki implementation mapping

1. **Dedicated execution isolation**
   - Keep desktop/browser/connector execution behind a per-owner isolated workspace or process boundary.
   - Separate the planner/model from the component that holds credentials and authorizes outbound effects.
   - Use a policy-enforcing egress gateway; no agent-originated network request should bypass it.
   - Treat a separate security monitor as an independent policy boundary, not a second unrestricted model with equivalent privileges.

2. **Credential non-disclosure**
   - Store connector credentials in OS-backed secret storage or an appropriately isolated credential broker.
   - Tools receive short-lived, narrowly scoped handles/capabilities rather than raw secrets.
   - Never put credentials in prompts, memory, task journals, logs, screenshots or model-visible browser fields.
   - Support connector revocation, token rotation and auditable scope changes.

3. **Permission granularity**
   - Distinguish read, draft, send, purchase, delete, share and administrative scopes.
   - Bind approvals to owner, connector, operation, exact arguments/target, task, policy revision, expiry and one-time nonce.
   - Re-check authorization immediately before the side effect and after any wait/retry.
   - Purchases and irreversible actions should require per-action approval; do not convert broad preferences into blanket approval.

4. **Goal and workspace continuity**
   - Extend the existing durable task journal/planner with explicit goals, milestones, dependencies, deadlines, blockers and next actions.
   - Side chats/workspaces should be views over owner-scoped task/conversation contexts, not separate memory silos.
   - Proactive suggestions must be opt-in, rate-limited, explain their evidence and provide snooze/disable controls.
   - Preserve a complete, inspectable history of planned, attempted, approved, denied, completed and verified actions.

5. **User-governed memory**
   - Reuse Yuki's existing provenance-aware memory and consent ledger.
   - Distinguish observed, inferred, user-confirmed and externally sourced facts.
   - Allow owner review, correction, expiry and deletion; propagate deletion through indexes, caches and derived artifacts.
   - Learning from conversation should improve retrieval/preferences/task strategies only under the configured consent policy; it must not silently retrain model weights.

## Consolidated Yuki engineering priorities

### P0 — before enabling high-impact computer/connector actions

- Complete a single side-effect authorization audit across desktop, browser, API, CLI, connectors, specialist workers, workflow retries and recovery.
- Replace descriptive/in-memory approval for production effects with durable exact-action grants and one-time redemption.
- Add independent egress/credential boundary, revocation and per-connector scopes.
- Implement hard user takeover, cancellation generation fencing and late-result rejection.
- Persist action evidence and verify postconditions before reporting success.
- Keep high-impact actions disabled until crash, race, replay, cross-owner, prompt-injection and cross-platform tests pass.

### P1 — product capabilities

- Real-time desktop interaction with ephemeral capture, visible status, annotations and user takeover.
- Long-running goal plans with checkpoints, pause/resume, bounded proactive updates and durable recovery.
- Shared owner-scoped memory across side chats and task spaces, with explicit memory controls.
- Connector capability profiles that separate read from write and support instant revocation.

### P2 — measured optimization

- Streaming inference and event-driven perception only after profiling.
- GPU acceleration (CUDA/C++, Triton, JAX, Mojo/MAX) only for demonstrated bottlenecks, with CPU fallback and parity tests.
- Rust only for narrow isolation/performance boundaries with clear ownership and cross-platform test coverage.

## Non-goals and safety constraints

- Do not copy Skydive, Muse, Sentinel, Muse Secure VM or proprietary model implementation.
- Do not enable always-on microphone/camera/screen capture by default.
- Do not let speed bypass approvals, audit, owner isolation, policy checks or postcondition verification.
- Do not let a model see raw passwords, payment details or long-lived connector credentials.
- Do not add duplicate memory, planner, approval, provider or orchestration systems.
- Do not claim AGI/ASI. Track measurable task competence, reliability, memory quality, latency, creativity evaluation and decision quality instead.

## Public references

- OpenAI, Meet Skydive: https://openai.com/index/meet-skydive/
- OpenAI Help Center, Using Skydive on Mac and Windows: https://help.openai.com/en/articles/20001745-using-skydive-on-mac-and-windows
- OpenAI Deployment Safety Hub, Skydive appendix: https://deploymentsafety.openai.com/gpt-6-1-terra/skydive
- Meta, Introducing Muse: https://about.fb.com/news/2026/09/introducing-muse-personal-ai-agent/
- Meta, Muse Does the Work. You Stay in Control: https://about.fb.com/news/2026/11/muse-is-rolling-out-to-more-people-around-the-world-muse-does-the-work-you-stay-in-control/
- Meta, Introducing Muse in the UK: https://about.fb.com/news/2026/11/introducing-muse-in-the-uk-a-personal-ai-agent-you-control/
