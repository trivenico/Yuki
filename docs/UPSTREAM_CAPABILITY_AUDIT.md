# Upstream capability audit for Yuki

Audit date: 2026-10-30. This is an architecture and feature review of the public repositories below, not a claim that their entire codebases were imported or independently security-audited.

## Upstream projects reviewed

- [Hermes Agent](https://github.com/NousResearch/hermes-agent) — README, project root and LICENSE. The repository describes persistent memory/procedural skills, model/provider configuration, messaging gateways, MCP, cron, context files, toolsets and interruptible CLI work. Its LICENSE is MIT.
- [AutoClaw](https://github.com/tsingliuwin/autoclaw) — README, safety notice, root and LICENSE. It emphasizes headless/container automation, portable skill packages, recipes/batch execution, OpenAI-compatible endpoints and browser tooling. Its LICENSE is MIT. Its own safety notice explicitly warns that unattended model-generated shell execution can damage systems or disclose credentials; Yuki should not copy its unattended-execution defaults.
- [OpenClaw](https://github.com/openclaw/openclaw) — README, root and LICENSE. It emphasizes cross-device assistant operation, messaging channels, provider configuration, extensions/skills, gateway and device nodes. Its LICENSE is MIT.
- [OpenJarvis](https://github.com/open-jarvis/OpenJarvis) — README, root and LICENSE. It emphasizes personal-device/local AI, selectable agents, skill packages, deep research, scheduled monitoring, model/runtime evaluation and deployment presets. Its LICENSE is Apache-2.0.
- [FyroDB](https://github.com/Rana718/FyroDB) — README, architecture and LICENSE. It is a Rust RESP-compatible in-memory database with a PostgreSQL cache-proxy mode. The repository advertises dual Apache-2.0/MIT licensing; verify per-file headers and dependency notices before copying individual files.
- [ODS](https://github.com/Osmantic/ODS) — README, licensing guide and installer phase contracts. Original ODS code is Apache-2.0, but the repository is mixed-license: Pixel under `vendor/pixel/` has a separate ODS-only grant and must not be extracted into Yuki; third-party components retain their own terms.

## Feature decisions for Yuki

| Pattern | Existing Yuki baseline | Recommended next action |
|---|---|---|
| Provider abstraction and local/offline model | Provider scaffold/config exists; no production LLM tool loop | Build a tested provider contract and explicit capability/readiness report before adding autonomy |
| Procedural skills | Skill registry and approval gate exist | Define a versioned portable skill manifest; reject unknown permissions and dependencies by default |
| Persistent memory and learning | Local notes and opt-in evolution review exist | Add export/import, schema versions, retention controls and backup/restore tests |
| Interruptible interaction | Chunked TTS interruption is partial | Add audio VAD integration and real hardware tests; do not advertise full barge-in yet |
| Messaging and device gateways | Not fully implemented | Add one channel at a time behind opt-in pairing, least-privilege scopes, rate limits and revocation |
| MCP | Restricted client primitive, not fully runtime-integrated | Add runtime discovery/status, explicit tool approval, audit trail and connection timeouts |
| Browser automation | Allow-listed read-only page reading | Keep browser in a disposable profile; later write actions must be separately permissioned |
| Headless/portable deployment | No complete portable distribution yet | Add root/path selection, environment checks, backup/restore, and Windows/Linux launch wrappers |
| Scheduled monitoring | Local daily evolution scheduler is process-bound | Add OS scheduler integration only after restart recovery, idempotency and opt-in consent |
| Security controls | Approval-gated skills and prompt scanning exist | Keep model-generated shell disabled by default; isolate risky jobs and test prompt injection adversarially |
| Evaluation/observability | CI tests exist, some integrations remain unverified | Add offline test fixtures, capability matrix, logs with secret redaction and reproducible integration checks |
| Hardware-aware model selection (ODS) | Provider configuration exists; no verified hardware-tier model recommender is claimed | Add a small, deterministic RAM/VRAM/backend probe and model-fit estimator; report estimates separately from actual inference tests |
| Service lifecycle and installer contracts (ODS) | Portable launchers and path handling exist; complete lifecycle/upgrade recovery is incomplete | Define owned setup phases, idempotency, rollback, secret/data preservation and cross-platform generated-config parity |
| Offline and degraded operation (ODS) | Native-intelligence architecture requires provider-independent startup | Add an offline acceptance lane that proves core CLI, memory and task inspection work without network or model credentials |
| Concurrency and persistence discipline (FyroDB) | SQLite repositories and durable task/knowledge stores exist | Keep SQLite/Postgres as authoritative stores; benchmark hot paths before introducing caches or alternate storage |
| Performance evidence (FyroDB) | CI quality gates exist; workload benchmarks are not a release gate everywhere | Add reproducible latency/memory benchmarks for selected bottlenecks, with hardware/workload metadata and no unverified headline claims |

## Import and licensing policy

Do not wholesale-copy files simply because a feature looks useful. Reimplement the patterns using Yuki's interfaces and tests where practical. Before copying any specific upstream file, inspect that file's license headers, dependencies, transitive licenses, and required attribution. Preserve notices for any copied/modified MIT files and satisfy Apache-2.0 notice and change-marking requirements when applicable. A repository-level license does not automatically clear third-party assets, bundled skills, model weights, or dependencies.

Specific boundaries from this audit:

- FyroDB's Rust concurrency primitives, RESP server, custom hash map and PostgreSQL proxy are not drop-in components for Yuki's Python application. Do not port its unsafe/concurrency-sensitive internals without a concrete measured need, a separate design, and dedicated correctness/performance tests.
- ODS installer and phase-contract patterns are reusable as architecture. ODS's full service stack, Pixel source, bundled artwork, model artifacts and third-party service images are not automatically reusable.
- Prefer a small, attributed, independently tested utility over importing an entire upstream subsystem.
- For any source-derived file, retain upstream copyright/license notices, add a prominent modification notice, record the exact upstream URL and commit, and include the required license/NOTICE material.

## Phase exit criteria

- No new capability is labelled supported solely because a module exists.
- Optional dependencies fail closed with actionable errors.
- Secrets, health data, tokens, browser profiles and personal memory are never committed.
- Tool execution remains approval-gated and bounded.
- Windows and Linux path/launch tests run in CI before claiming portable support.
- Install, upgrade, rollback and backup/restore paths are idempotent and tested on supported platforms.
- Model recommendations include their hardware assumptions and do not claim inference readiness until an actual inference check succeeds.

## Implemented upstream reuse — 2026-10-30

### OpenJarvis benchmark statistics

- Source: [`src/openjarvis/bench/_stats.py`](https://github.com/open-jarvis/OpenJarvis/blob/336a68ac3b6206e3f3037c5c6d9d40722c4ab4cb/src/openjarvis/bench/_stats.py)
- Reused file: `providers/evaluation_stats.py`
- Integration: `providers/model_evaluation.py` now reports mean, p50, p95, min, max and standard deviation for successful inference latency samples.
- License: Apache-2.0. The complete upstream license is included at `licenses/Apache-2.0-OpenJarvis.txt`; see `THIRD_PARTY_NOTICES.md`.
- The statistics helper is copied from upstream with an attribution header. Yuki's integration and surrounding evaluation code remain Yuki-owned code.

### OpenClaw / Hermes portable skill format

- OpenClaw's [SKILL.md format documentation](https://github.com/openclaw/openclaw/blob/80b9e7b71fb262a53a37bda6d29c32e4e1ef0f8d/docs/tools/skills.md) and Hermes Agent's [example skill](https://github.com/NousResearch/hermes-agent/blob/088f657ecf77674c7b8e2ededf4e3576d82e042c/optional-skills/software-development/subagent-driven-development/SKILL.md) informed Yuki's Markdown importer in `core/skill_packs.py`.
- This is a compatibility implementation of the documented frontmatter format, not copied upstream parser code.
- Imported skills are converted to Yuki's existing data-only JSON pack format. Unknown frontmatter fields, duplicate keys, YAML aliases, oversized content and unsafe names are rejected.
- Imported risk defaults to high; metadata never grants tool, shell, network or account permissions. Existing approval and audit gates remain authoritative.
- Upstream skill content is not automatically downloaded or executed.

### Bundled Hermes debugging skill

- Source: [Hermes Agent systematic-debugging skill](https://github.com/NousResearch/hermes-agent/blob/0f3fcacd3f92d02d163789b4c3441b6388f8753d/skills/software-development/systematic-debugging/SKILL.md)
- Yuki file: `skills/upstream/hermes/systematic-debugging/SKILL.md`
- License: MIT; full license at `licenses/MIT-Hermes-Agent.txt`; attribution recorded in `THIRD_PARTY_NOTICES.md`.
- The skill was adapted to remove Hermes-only tool invocations and replace them with Yuki's actual capability and verification boundaries. It is bundled as an opt-in skill file; it is not automatically loaded or executed.
- Regression coverage imports the bundled file through Yuki's real `read_skill_pack` and `install_skill_pack` path, verifies MIT provenance and high-risk approval behavior, and checks that unsupported `delegate_task` calls are absent.

## FyroDB and ODS review — 2026-12-03

### FyroDB: patterns retained, engine not imported

- Reviewed upstream `README.md`, `ARCHITECTURE.md` and `LICENSE`.
- Useful design lessons: distinguish map admission from per-entry value guards and epoch-based reclamation; make snapshot pre-image capture and observer ordering explicit; bound batches and buffers; measure hot-key contention separately; publish benchmark hardware and workload conditions.
- Decision: no FyroDB engine files are copied. Yuki is Python-first and already has SQLite-backed durable repositories. Adding a Rust RESP server or a second authoritative database would increase deployment and recovery complexity without a demonstrated bottleneck.
- Future implementation candidate: a benchmark-only suite for Yuki's actual task queue, memory retrieval and audit paths. Introduce a cache only after those measurements identify a bottleneck and define invalidation/consistency semantics.

### ODS: operational contracts adapted, restricted source excluded

- Reviewed upstream root and product README, `LICENSE`, `ods/LICENSING.md` and `ods/docs/INSTALLER_PHASE_CONTRACTS.md`.
- Useful design lessons: separate library definitions from ordered executable phases; each phase owns a narrow mutation surface; reruns preserve secrets and user data; generated configuration writers stay synchronized across platforms; UI output must not change exit codes or structured progress; non-interactive execution must be deterministic; phase-specific validation is documented.
- Decision: adopt these contracts in Yuki's installer/portable-runtime design rather than transplant ODS's installer or service stack. Pixel and Pixel-derived code are expressly excluded because their license is limited to use within ODS. Third-party services, models, fonts and artwork require independent license review.
- Candidate implementation order: (1) inventory Yuki launch/setup writers, (2) define phase ownership and idempotency tests, (3) add offline preflight and capability diagnostics, (4) test backup/restore and upgrade rollback, (5) run the cross-platform clean-install matrix.

### Scope and evidence

This update records a source review and architecture decisions. It does not claim that ODS installers, FyroDB internals, or new model-management code have been integrated into Yuki. Any future code reuse must cite an exact upstream commit and path, include the applicable license and modification notice, and pass Yuki-specific security and regression tests.
