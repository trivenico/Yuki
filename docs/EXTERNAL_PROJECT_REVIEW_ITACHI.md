# External project review: ITACHI

**Reviewed:** 2026-12-22  
**Reference repository:** https://github.com/techgptoffical/ITACHI  
**Reviewed revision:** `63225c27faaa5bbaa6f00bf1634b80897f3fd97a`  
**Reference release:** `v0.9.0`  
**Yuki integration target:** `main`  
**Status:** research and selective-adoption record; no ITACHI source code copied.

## Executive summary

ITACHI is a Windows-first personal assistant implemented in C#/.NET. Its public README and architecture describe a desktop cockpit, typed and voice interaction, local or hosted model providers, task planning, memory, research, UI automation, connectors, and a local/phone encrypted mailbox.

The most reusable contribution is its end-to-end product composition: a deterministic fast path for understood commands, a model-driven tool path for less structured requests, one authorization gate for effects, a fact-oriented memory store, and visible verification before the assistant reports an action as complete.

Yuki already has substantial foundations in these areas. The right response is to strengthen existing Yuki components and contracts, not import ITACHI wholesale or create parallel identity, memory, planner, provider, or permission systems.

ITACHI describes itself as an early release. Its README says it was developed and tested on one Windows 11 PC, with Windows 10 support not yet tested on real hardware. Its security document says no independent security review has been done. The published GitHub Build workflow succeeded for the reviewed head, but the workflow builds projects; its own comment says hardware-dependent tests run on a real PC. These facts do not establish production readiness.

## Repository and licence observations

- Repository: `techgptoffical/ITACHI`; public, non-fork, default branch `main`.
- Reviewed head: `63225c27faaa5bbaa6f00bf1634b80897f3fd97a`.
- Release: `v0.9.0`, published 2026-12-21.
- Primary language: C#; target .NET 10 and Windows APIs.
- Repository declares MIT licensing. Its `NOTICE.md` says the ITACHI name and eye design are not covered by that licence. Third-party dependencies, models, fonts and media have separate licence terms.
- No source files, assets, model weights, trademarks, artwork or branding were copied into Yuki for this review. This document records architectural observations only. Any future code reuse requires a file-by-file licence and provenance review, including dependencies and generated assets.

## Architecture observed

### 1. Split UI and core service

The architecture separates the desktop spatial/overlay surface from the core assistant service, settings UI and CLI. Components communicate over an account-restricted local named pipe rather than opening a general network listener. The documentation says the UI can reconnect if the core restarts, and model child processes are managed so they do not intentionally outlive the core process.

**Yuki application:** preserve the lightweight canonical `main.py` dispatcher and modular Python service boundaries. Keep desktop, web/API, CLI and workers as clients of the same authenticated application services. A local IPC transport may be useful for a future desktop isolation boundary, but should be adopted only with authenticated peer identity, OS ACLs, message limits, versioning, cancellation and reconnect tests.

### 2. Fast path and model-driven path

ITACHI routes understood commands to deterministic handlers and sends less structured requests through a model/tool loop. The inspected assistant source records turns, supports cancellation/interrupt, applies a bounded tool-step count, tracks whether context came from external sources, and uses a separate deeper-reasoning decision.

**Yuki application:** benchmark deterministic routing against the current orchestrator before adding another router. Add acceptance tests for latency, exact command behavior, ambiguity, cancellation, tool-step limits, and safe fallback. Never let the fast path bypass Yuki authorization, audit, owner scoping or postcondition verification.

### 3. Central Guardian boundary

ITACHI's `GuardianService` classifies capabilities by risk, rejects state-changing instructions from external content, binds approvals to canonicalized arguments, expires approvals, and consumes them once. It also has an emergency stop that cancels running work. The documented policy distinguishes read, reversible, consequential and irreversible actions.

**Yuki application:** this is a strong design reference for a unified action contract. Yuki should retain its own authenticated-principal and durable task/approval architecture. Verify that every tool, desktop action, connector, workflow, delegated specialist and recovery path re-authorizes immediately before the effect. Approvals must be durable where required, bound to owner, task, exact action/arguments, target, expiry and one-time nonce; they must not become reusable blank cheques. Emergency stop must cancel workers and reject late results, not merely stop the UI.

### 4. Fact-oriented memory

ITACHI's memory stores entities and facts with certainty, confidence, origin, source, expiry and correction history. It keeps contradictions instead of silently overwriting better-supported facts, and its tests cover restart persistence, correction and owner-only forgetting.

**Yuki application:** extend the existing provenance-aware, consent-controlled memory and retrieval system. Useful acceptance criteria:
- every durable memory item has owner scope, source/provenance, confidence/certainty, sensitivity, creation/update time and retention/expiry;
- owner corrections supersede older facts without erasing the audit explanation unless the owner requests full erasure;
- untrusted web, mail, file and model content cannot confirm facts or override owner-confirmed facts;
- contradictions are surfaced rather than silently resolved;
- retrieval is principal-filtered and freshness-aware;
- forgetting propagates through primary stores, indexes, caches and derived artifacts, with incomplete deletion reported honestly.

Do not introduce a second memory database or treat conversation logs as automatically approved memories.

### 5. Planning and event history

ITACHI combines tasks, dependencies, working-time planning, reminders and a persistent event log. Its event publisher persists before notifying subscribers and deduplicates repeated events. The Guardian history is append-only and hash chained, with a verification routine.

**Yuki application:** strengthen existing task planner, durable agent task journal, events and audit trail. Add event schema versioning, bounded subscriber queues with explicit overflow metrics, replay/reconciliation semantics, correlation IDs and retention rules. Hash chaining is tamper evidence, not a substitute for access control, secure backups or external anchoring.

### 6. Voice and local model lifecycle

ITACHI documents a local wake-word/VAD/Whisper/TTS chain, optional hosted live voice, visible microphone states, and explicit controls. Its local model process is started on demand, can be suspended/released when idle, and is managed as a child process. The offline model download code records expected sizes and SHA-256 digests and checks downloads before use.

**Yuki application:** Yuki's voice architecture already specifies opt-in standby, local wake processing, persistent microphone indicators, no idle audio retention, OS permission respect and separate camera controls. Use ITACHI as an implementation reference for device lifecycle and staged latency measurement, not as a reason to enable always-on capture by default. Extend Yuki's model artifact verification with signed/provenance-aware manifests, archive traversal protections, atomic installation, disk/resource quotas, cancellation and rollback tests. A SHA-256 digest is only meaningful when the expected digest itself comes from a trusted channel.

### 7. Encrypted phone mailbox

ITACHI's optional phone bridge uses client-side authenticated encryption and stores token fingerprints at the relay. Its documentation limits phone messages to a small task/note surface rather than arbitrary desktop actions.

**Yuki application:** consider only as a separately scoped future connector. Before implementation require device enrollment and revocation, token rotation, replay/idempotency protection, monotonic sequence handling, message expiry, strict schemas and size limits, rate limits, audit correlation, backup/restore, and proof that phone-originated messages cannot expand permissions or invoke arbitrary tools. Do not reuse ITACHI's keys, protocol, worker or source code.

## Yuki overlap and adoption map

| ITACHI concept | Existing Yuki area | Recommended action |
|---|---|---|
| Provider-neutral local/cloud reasoning | `providers/`, `yuki_providers.py`, `core/inference_runtime.py` | Reuse current provider contracts; improve capability/health reporting, private-context routing and bounded fallback. |
| Fast commands + bounded tool loop | `yuki_orchestrator.py`, `yuki_agent_runtime.py`, `main.py` | Add measured fast-path coverage and regression tests; keep `main.py` canonical. |
| Guardian/action permission model | `yuki_security.py`, `yuki_approvals.py`, API and desktop action boundaries | Audit end-to-end enforcement and durable exact-action approvals; do not treat the in-memory approval helper as a production authorization system. |
| Provenance-aware memory and corrections | Existing memory/evidence/provenance modules and consent-aware learning | Improve fact certainty, contradiction handling, owner correction and deletion propagation without creating a parallel store. |
| Tasks, dependencies and daily planning | Existing planner, task store and durable agent journal | Improve scheduling quality, idempotency, event replay and recovery. |
| Voice state and local wake pipeline | `docs/VOICE_ALWAYS_READY_ARCHITECTURE.md`, desktop voice modules | Implement only behind explicit opt-in and privacy lifecycle controls; cross-platform adapters first. |
| Desktop UI automation | Existing desktop/automation and guarded tool runtime | Reuse the central authorization and audit boundary; no direct model-to-OS calls. |
| Encrypted phone relay | No adoption justified by this review alone | Evaluate a provider-neutral secure mailbox design only after threat model and device lifecycle requirements. |
| Hash-chained action history | Existing audit/event ledger work | Verify tamper evidence, access control, retention, backup and recovery; avoid duplicate ledgers. |
| Verified offline model downloads | Existing model discovery/registry and artifact tooling | Audit trusted digest/signature provenance, atomicity and extraction safety. |

## Prioritized implementation candidates

### P0 — correctness and safety

1. **End-to-end action-boundary audit:** enumerate all side-effecting entrypoints (API, desktop, CLI, connector, agent, workflow, worker, recovery). Prove they use the same authenticated principal, policy, approval and final recheck.
2. **Approval lifecycle tests:** exact arguments and target binding, expiry, one-time use, restart, owner revocation, concurrent redemption, cancellation and stale-worker rejection.
3. **Postcondition verification:** distinguish requested, attempted, succeeded and independently verified outcomes. The assistant must not claim completion from a model response alone.
4. **Memory trust and erasure tests:** owner-vs-external contradiction, provenance preservation, scope isolation, expiry, deletion through indexes and derived stores.

### P1 — useful assistant quality

5. **Fast-path evaluation:** build a representative command/ambiguity suite; measure p50/p95 latency and wrong-action rate against model-only routing.
6. **Fact-centric memory improvements:** certainty/confidence and correction explanation integrated into existing provenance-aware storage.
7. **Planning quality:** calendar/working-time constraints, task dependencies, rescheduling explanations and reproducible schedule tests.
8. **Provider lifecycle:** capability checks, local model readiness, private-data policy, timeout/cancellation and graceful fallback with explicit provider identity.
9. **Voice lifecycle:** device state machine, wake false-accept/false-reject measurements, mute/permission-loss behavior and no-idle-retention tests.

### P2 — optional integrations and acceleration

10. **Phone mailbox:** only after protocol threat model, device revocation and replay tests.
11. **Local IPC hardening:** only if desktop process isolation provides a measurable security/reliability improvement.
12. **Performance acceleration:** profile first. Use CUDA/C++, Triton, JAX, Rust or other native paths only for measured bottlenecks behind portable interfaces. ITACHI is a product-composition reference, not evidence that Yuki needs to adopt its language stack.

## Explicit non-adoptions

- Do not port ITACHI's Windows-only UI or C# service architecture into Yuki's Python/TypeScript product.
- Do not copy its model, wake-word, voice, font, sound, artwork, eye design, name, or phone bridge.
- Do not introduce a second memory, planner, provider registry, permission engine, event bus or task queue.
- Do not enable always-on microphone/camera capture by default.
- Do not infer AGI/ASI from tool use, memory, voice or a multi-agent catalog. Measure task success, factuality, latency, robustness, privacy, safety and recovery instead.
- Do not claim production readiness from a successful compile or a green targeted test suite.

## Evidence and limitations

Sources reviewed at the reference revision:
- `README.md`
- `docs/ARCHITECTURE.md`
- `docs/SECURITY.md`
- `docs/INTEGRATIONS.md`
- `docs/THIRD_PARTY_LICENSES.md`
- `CONTRIBUTING.md`
- `.github/workflows/build.yml`
- `src/Itachi.Core/Guardian/Guardian.cs`
- `src/Itachi.Core/Store/Memory.cs`
- `src/Itachi.Core/Store/Events.cs`
- `src/Itachi.Service/Assistant.cs`
- `src/Itachi.Service/Brain.cs`
- `src/Itachi.Service/Tools.cs`
- `src/Itachi.Service/Voice/Conversation.cs`
- `src/Itachi.Service/Parts.cs`
- `src/Itachi.Service/Connect/Phone.cs`
- `cloud/worker.js`
- selected tests in `tests/Itachi.Tests/`

The review was source/document inspection plus public GitHub metadata. It did not build or execute ITACHI, independently verify its security claims, inspect every line of its 220-file tree, or perform a penetration test. The GitHub Build workflow run for the reviewed head completed successfully; that result is not a production certification.
