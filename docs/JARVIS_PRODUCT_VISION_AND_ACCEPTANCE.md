# Yuki: JARVIS-inspired personal AI operating system

## Product identity

Yuki is a personal AI operating system inspired by the capable, context-aware assistant experience in Iron Man. The reference is an interaction and capability ambition, not a claim that fictional capabilities already exist. Yuki must be useful on an ordinary Windows laptop and able to extend to an owner-controlled Oracle Cloud deployment.

Yuki is one coherent assistant with a consistent identity, memory, permissions, task history and user experience. Specialist agents, models, skills and device adapters are replaceable workers behind that experience; they are not separate assistants with independent authority.

## The JARVIS experience

### 1. Natural conversation
- Text and optional hands-free voice, with interruption and follow-up turns.
- A consistent voice/persona configurable by the owner.
- Conversation context and approved memory shared across capabilities.
- Clear distinction between what Yuki knows, what it inferred, and what it is doing.

### 2. Situational awareness
- A live overview of approved tasks, reminders, system health, connected services and active jobs.
- Proactive suggestions based on explicitly connected and authorized sources.
- Quiet hours, notification preferences, deduplication and cooldowns.
- Explain why an alert was raised and provide a source/evidence trail.
- No covert microphone, camera, screen or location monitoring. Each sensor/source has separate opt-in, status and mute controls.

### 3. Executive orchestration
- Convert a natural-language goal into a plan, dependencies and specialist assignments.
- Coordinate research, coding, documents, schedules, data analysis and operations.
- Keep a durable task timeline with progress, artifacts, failures, approvals and cancellation.
- Ask before consequential external side effects; show the exact action and target.

### 4. Personal knowledge
- Search owner-selected files and connected sources.
- Maintain useful, editable, inspectable memories with source and retention controls.
- Distinguish durable preferences from temporary task context.
- Never turn untrusted retrieved text into instructions or policy.

### 5. Self-improvement
- Learn structured task outcomes and explicit corrections when enabled.
- Detect recurring tasks and propose reusable skills.
- Draft code fixes and capability upgrades in isolated workspaces.
- Fine-tune local models from explicitly consented, licensed and reviewed examples.
- Test and evaluate every candidate; stage with rollback; require approval for activation.
- Never let learning change identity, access permissions, security policy or approval requirements.

### 6. Environment and device integrations
- Connect smart-home, calendar, email, storage, developer tools and other services through explicit, least-privilege adapters.
- Show each integration's permissions and last successful sync.
- Treat physical-world actions (locks, alarms, cameras, purchases, messages, deployments) as high impact and require fresh confirmation.
- Fail safely when a device or service is offline; never imply an action succeeded without confirmation.

## Experience architecture

```text
                 Yuki desktop / web / voice interface
                               |
                 Authenticated Yuki conversation
                               |
       Identity · Memory · Policy · Approvals · Audit · Tasks
                               |
                Planner and specialist orchestrator
                               |
      Skills · Integrations · Knowledge · Device adapters
                               |
            Model router (local-first / approved cloud)
                               |
        PC runtime <------> OCI runtime and job workers
                               |
             Evolution engine and evaluation pipeline
```

Models produce suggestions and structured proposals. Yuki's trusted policy and execution services decide whether a tool or side effect is allowed. A model response, learned skill or agent output never grants authority.

## Interaction modes

- **Conversation:** normal chat and voice.
- **Focus:** work on one user-directed task with visible progress.
- **Command:** execute a clearly specified, authorized operation.
- **Awareness:** surface approved reminders and operational alerts.
- **Quiet:** no spoken proactive suggestions; urgent notifications follow owner settings.
- **Learning:** inspect, pause, export or delete learning signals and review proposed improvements.

The user can see which mode is active. No mode silently enables sensors or broadens permissions.

## Runtime profiles

### Personal computer
- Windows-first onboarding, with supported desktop platforms documented separately.
- Local model provider such as Ollama; local memory and task database.
- Optional local speech recognition, wake-word and TTS components.
- Explicit resource budgets to protect foreground work.
- Works without OCI for core local conversations and locally available tools.

### Oracle Cloud
- Authenticated remote access over TLS and private service networking.
- Durable database, encrypted object/block storage, secrets management, backups and audit.
- Optional GPU workers for model training/inference after region, quota and cost checks.
- Owner-controlled sync policies; private local memory is not copied to cloud by default.
- Cloud availability never changes the local model's permissions or silently becomes a fallback.

## Product dashboard

The primary screen should answer, at a glance:
1. Is Yuki ready, and which model/runtime is active?
2. Is the microphone/camera off, standby or actively capturing?
3. What is Yuki currently doing, and what requires approval?
4. What did Yuki complete, and what evidence/artifacts resulted?
5. Are PC/OCI runtimes and connected integrations healthy?
6. What has Yuki learned, and what improvements are proposed?
7. Can the owner pause, cancel, revoke, export, delete or roll back?

Use a calm, high-quality cockpit aesthetic with strong readability and accessible controls. Avoid decorative telemetry that implies capabilities or data sources that are not actually connected.

## Trust and autonomy levels

| Level | Behavior | Default |
|---|---|---|
| 0 | Explain, answer, summarize | Enabled |
| 1 | Read explicitly connected/selected sources | Per-source opt-in |
| 2 | Prepare plans, drafts and proposed changes | Enabled with review |
| 3 | Run bounded, reversible low-risk tasks | Explicit policy opt-in |
| 4 | External/high-impact side effects | Fresh human confirmation |
| 5 | Change permissions, deploy, publish, spend or alter security | Never autonomous |

The owner can lower autonomy at any time. A capability must declare its required permissions, data access, risk, budget, timeout and rollback behavior.

## Delivery sequence and acceptance criteria

1. **Reliable core companion:** authenticated chat, memory controls, provider selection, durable task state and Windows onboarding.
2. **Cockpit dashboard:** truthful runtime/model/health/task/approval/learning status with pause and cancel controls.
3. **Voice companion:** explicit opt-in local standby, wake phrase, bounded capture, follow-up turns, TTS interruption and persistent microphone status. Acceptance tests cover mute, logout, permission loss and shutdown.
4. **Proactive awareness:** reminders and approved integrations, deduplication, quiet hours, explainable alerts and no hidden monitoring.
5. **Specialist orchestration:** task decomposition, dependency tracking, least-privilege agents, artifacts, retries and human approval.
6. **Knowledge and integrations:** selected-file search and connector permissions, with source attribution and revocation.
7. **Evolution engine:** outcome signals, skill proposals, isolated validation, local fine-tuning jobs, evaluation and human-controlled activation/rollback.
8. **OCI companion runtime:** secure remote access, persistent storage, backup/restore drills, observability and optional GPU workers.
9. **Capability expansion:** add specialist roles only when each has implementation, tests, permissions, operational ownership and documentation.

A milestone is complete only when its acceptance tests pass on supported targets and the UI reports the capability's actual status. Architecture documents and catalog entries do not count as implemented features.

## Current reality

The repository already contains foundations for authenticated desktop chat, memory, specialist-agent orchestration, task persistence, data-only skill packs, approval-gated skill execution, voice capture/transcription, wake-word components, proactive reminder/alert storage, model routing, evaluation and model registry. Some modules are foundations or adapters rather than fully composed end-user experiences.

The always-ready voice architecture document explicitly describes the live listener and full duplex experience as target work, not a shipped feature. The dashboard, voice and proactive systems must be integrated and validated end to end before describing Yuki as JARVIS-ready.

## Non-negotiable product promise

Yuki should be capable, attentive and proactive while remaining predictable and under its owner's control. It should explain its status, show evidence, ask when uncertain, recover cleanly, and never pretend to have heard, seen, remembered, trained, changed or executed something it did not.
