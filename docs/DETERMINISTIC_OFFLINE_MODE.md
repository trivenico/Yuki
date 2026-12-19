# Deterministic offline mode

Yuki supports an explicit model-free mode for disconnected or keyless environments. Select it with the interactive `yuki setup` command. This mode uses the OfflineProvider: no model is loaded, no inference API is called, and the provider makes no network requests.

## What works without an LLM or API key

- The integrated terminal and local application can start with the offline provider.
- Built-in registered skills can be listed with `/skills` and invoked with `/skill NAME [ARG]`; each skill remains subject to the configured permission/approval path.
- Local memory commands, reminders, readiness/health diagnostics, and other deterministic local operations continue to work where their required local dependencies are installed.
- The bounded Planner can decompose supported goal patterns into inspectable task DAGs. This is deterministic pattern-based planning, not general reasoning.
- Structured task, approval, audit, and workflow storage can persist local state without cloud credentials.

## What offline mode does not provide

- OfflineProvider is a deterministic response adapter, not a language model. It does not understand arbitrary instructions, generate novel code, reason over unfamiliar problems, or propose tool calls.
- The ordinary chat execution loop has no implicit tool authority. Its default tool registry is deny-all; the offline provider also rejects tool definitions.
- Provider-backed specialist handlers do not become intelligent merely because they are registered. With OfflineProvider they return only the provider's bounded deterministic responses.
- Voice wake-word detection requires a separately installed, explicitly selected local model and optional audio dependencies. It is not an LLM substitute.
- No model weights are trained or updated by memory, ratings, task outcomes, or deterministic insights.

## Model-optional architecture target

Keep deterministic tools, skills, workflow handlers, memory retrieval, authorization and audit independently callable through typed task contracts. A deterministic router may select only registered capabilities from an explicit command schema or a narrowly tested intent grammar. Unknown or ambiguous requests must ask for clarification or return unsupported; they must never trigger arbitrary shell execution or broaden permissions.

When a compatible local model is installed, it may improve language understanding and plan proposals without requiring a cloud API key. Cloud providers remain optional and explicit. Neither a local nor cloud model may authorize its own tool calls.

## Human feedback and RLHF boundary

The authenticated `POST /v1/learning/feedback` endpoint records structured, owner-scoped ratings and outcomes only after local-learning consent. Separate model-training consent marks eligible signals; it does not start training. A real RLHF/preference-learning pipeline still requires consented and licensed preference examples, dataset provenance and deletion controls, a reward/preference objective (for example DPO or reward-model training), isolated training jobs, held-out and safety evaluation, model registry/versioning, staged rollout, human approval and rollback.

**Acceptance rule:** report offline mode as deterministic/model-free, not as equivalent to general-purpose AI. Report each registered capability only when its implementation, policy boundary, tests and runtime wiring are verified.
