# Yuki

Yuki is a modular personal-agent project combining a companion interface, guarded skills, local memory, developer workflows, optional voice, and defensive security-lab foundations.

**Readiness status: not production-ready yet.** A bounded JSON-based model-guided task loop is now present and requires fresh approval for every registered-skill invocation; it is not a production-grade native tool-calling/ReAct runtime. There is no autonomous project builder, always-on wake-word service, tested custom wake-word model, production firewall auto-expiry/recovery, or independent security review. This repository deliberately reports those gaps rather than implying that module files alone make a finished assistant.



## Native intelligence direction

Yuki owns its identity, memory, planning, permissions, task execution, and local workflows. External model providers are optional adapters rather than the authority for core behavior. See [Native intelligence architecture](docs/NATIVE_INTELLIGENCE_ARCHITECTURE.md) for the decision, degraded-operation requirements, and acceptance criteria. This is an architectural direction; Yuki does not yet claim to contain a trained foundation model.

## Release readiness and progress

See [release readiness and progress](docs/RELEASE_READINESS.md) for the current estimated completion, what is usable today, and the explicit gates for a practical personal MVP. The percentage is an engineering estimate, not a test-derived score.

## Configure a real model provider

Follow the [provider setup and live acceptance guide](docs/PROVIDER_SETUP.md) to configure OpenAI-compatible, local Ollama, or Gemini CLI inference without storing credentials in the repository. A successful mock test is not real-provider acceptance.

## Minimal project structure and navigation

Keep the repository easy to navigate by giving each responsibility one clear home. The current codebase still has legacy root-level Python modules; they are kept in place during the first cleanup pass to avoid breaking imports, scripts, and Windows launchers. **Do not bulk-move files until the import graph and packaging tests are in place.**

### Target layout

```text
Yuki/
├── yuki.py                 # stable CLI entry point (temporary compatibility facade)
├── config.yaml             # non-secret defaults only
├── requirements.txt        # minimal runtime dependencies
├── src/yuki/
│   ├── app.py              # application composition and lifecycle
│   ├── agent/              # orchestration and model interaction
│   ├── providers/          # Ollama and cloud provider adapters
│   ├── memory/             # memory, retrieval and persistence
│   ├── tasks/              # durable task state and workers
│   ├── skills/             # skill contracts, registry and reviewed skills
│   ├── security/           # policy, approvals, audit and isolation
│   ├── tools/              # bounded tool interfaces and implementations
│   ├── interfaces/cli/     # terminal UX
│   ├── interfaces/desktop/ # desktop UX
│   └── config/             # configuration schema and validation
├── tests/
│   ├── unit/
│   ├── integration/
│   ├── security/
│   └── acceptance/
├── scripts/                # setup, diagnostics and smoke tests
├── docs/                   # setup, architecture and operations
├── assets/                 # static UI assets only
└── data/                   # ignored runtime data; never committed
```

This is the target layout, not a claim that the migration is already complete.

### Rules

1. One shared application/service layer powers both CLI and desktop. UI code must not duplicate model routing, memory, task orchestration, or security policy.
2. Provider adapters live together behind one contract. Timeouts, response limits, safe HTTP handling, and normalized errors are shared behavior.
3. Approval, audit, workspace containment, and tool policy each have one authoritative implementation.
4. Skills are bounded capabilities, not independent hidden agents. They cannot bypass approvals or spawn arbitrary shell/code execution.
5. `config.yaml` contains defaults only. API secrets stay in environment variables or the OS credential store. User data, databases, logs, model downloads, and generated artifacts stay in a configured user-data directory outside source control.
6. Tests mirror the architecture: fast unit tests, deterministic integration tests, security tests, and opt-in acceptance tests for real Ollama/cloud calls.
7. Keep root files limited to stable entry points, project metadata, and essential config. Put scripts in `scripts/`, architecture/operations docs in `docs/`, and static resources in `assets/`.
8. Avoid speculative top-level folders, duplicated roadmaps, one-file-per-phase modules, and unused dependencies. Every package must have a clear owner and purpose.
9. Root-level legacy modules remain compatibility facades during migration. Move one domain at a time, update imports, add regression tests, and remove old paths only after clean-install CI passes.

### Safe cleanup order

1. Inventory tracked files, import edges, entry points, generated data, duplicates, and unused modules.
2. Add reproducible packaging and repository-wide syntax/static checks before moving code.
3. Migrate configuration and provider contracts first; retain compatibility imports.
4. Migrate agent/runtime, memory/tasks, tools/skills, and security one domain at a time.
5. Make CLI and desktop call the same application layer.
6. Reorganize tests without losing coverage; validate Windows and Linux clean installs, real Ollama inference, persistence, and rollback.
7. Remove compatibility facades only when import search and CI prove no supported consumer relies on them.

## Isolated developer execution

The threat model and backend acceptance gates for running generated code are documented in [Isolated execution threat model](docs/ISOLATED_EXECUTION_THREAT_MODEL.md). The Docker argv builder requires digest-pinned images and restrictive flags, but it does not launch Docker or verify rootless daemon isolation. Runtime capability declarations are not proof of enforcement. The current allow-listed test runner executes on the host and is not a sandbox; the regression-plan adapter rejects host execution until a separately validated isolated backend is available. Do not run untrusted generated code through the host runner.

## External SSD portability

Yuki now has portable data/config path resolution and starter launchers for Windows and Linux/macOS. It is not yet a zero-install self-contained executable; compatible Python and optional dependencies are still needed on each host. See [External SSD setup and security checklist](docs/PORTABLE_SSD.md) and [Upstream capability audit](docs/UPSTREAM_CAPABILITY_AUDIT.md).

## Course and interview coaching

The registered `course_coach` skill provides bounded workflows for `explain TOPIC`, `lab TASK`, `quiz TOPIC`, `study_plan GOAL`, and `interview ROLE`. It is a workflow scaffold, not a connected AI tutor: it does not execute lab commands, access course accounts, or submit assessments. Tailored explanations, interactive quiz evaluation, and adaptive interview feedback require a real LLM provider integration.

## Conversational roles and trusted skill plugins

Yuki includes a `role` skill with `list`, `current`, and profile names such as `companion`, `tutor`, `interviewer`, `developer`, `security`, and `marketing`. These profiles guide interaction style only; they never grant tool permissions.

A controlled plugin loader is available in `core/plugin_loader.py`. Plugin discovery is **disabled by default** in `config.yaml`. To enable discovery after reviewing the code, set `plugin_discovery_enabled: true`. With `trusted_plugin_modules: []`, no external module is trusted; add exact module names (without `.py`) to that list. For a reviewed plugin at `skills/my_helper.py`, add `my_helper`. If you specifically want future `.py` files auto-discovered without listing each one, set `trusted_plugin_modules: ["*"]` only after reviewing every Python file in `skills/`: this explicitly trusts all modules in that package, including future files, and can execute their code with Yuki's permissions. Keep discovery disabled unless you accept that risk.

A plugin must define a concrete subclass of `skills.base.Skill`, implement `run(self, argument="")`, and provide a unique simple `name`, `description`, and safe input validation. The loader imports the module and instantiates the class with no arguments. Plugin imports execute Python with Yuki's permissions: this is **not a sandbox**. Never trust downloaded or user-supplied plugin code without reviewing it. Duplicate skill names are skipped; discovery failures do not crash core startup.

## Ruflo-inspired capability infrastructure

- `skills/discovery.py` is a discovery prototype that scans skill modules and reports import failures. It is **not wired into the default registry** because importing arbitrary Python executes it with Yuki's permissions; a reviewed plugin trust policy is required first.
- `core/capabilities.py` exports registered skill descriptions as JSON for future UI use. It does not create a web dashboard.
- `core/token_usage.py` records local session token counts, distinguishes estimates from exact provider metadata, and reports threshold/spike alerts. It is not yet connected to Ollama or a real LLM provider, so no actual model usage is being monitored yet.
- `core/mcp_client.py` supports allow-listed HTTPS MCP discovery and approved tool calls, but it is not connected to the runtime command/registry/UI flow. Discovery never grants permission to execute a tool.
- See [Ruflo adoption audit](docs/RUFLO_ADOPTION_AUDIT.md) for limitations and security requirements.

## Connected capabilities in this revision

- `yuki.py`: terminal runtime wires the registry, approval gate, local memory/search, bounded planner, knowledge indexer, optional speech, optional read-only Gmail, Nmap, Docker, defensive packet alerts, dry-run firewall and optional Textual dashboard.
- `skills/registry.py`: registers time/system/files, interview practice, allow-listed web fetch/deep-read, local knowledge graph, local health log, defensive remediation suggestions, optional Playwright browser reading, YouTube caption retrieval, and optional read-only Gmail search. Optional integrations fail safely when dependencies are missing.
- `core/planner.py`: creates a bounded inspectable proposal. It does not execute the plan.
- `core/vector_memory.py`: persistent local lexical search over user-approved notes. It is not an embedding/vector database.
- `knowledge/indexer.py`: indexes owner-approved workspace text files and text-layer PDFs with page-aware chunks, source hashes, and bounded extraction. PDF parsing is optional (`pip install -r requirements-documents.txt`); scanned-PDF OCR and DOCX extraction are not enabled.
- `knowledge/knowledge_graph.py`: local entities, typed relations, and Obsidian Markdown export. This is explicit CRUD/export; no automatic “dream cycle” is implemented.
- `companion/health_tracker.py`: opt-in local health/habit notes and CSV export. It is not medical advice; medication reminders, streak analytics and proactive health recommendations are not implemented.
- `automation/workflow_engine.py`: bounded allow-listed step runner with approval gates; it does not start schedulers, webhooks, or background jobs.
- `core/prompt_guard.py`: heuristic prompt-injection signal scanning for untrusted browser/deep-read text and MCP tool results. It is not a security boundary or proof that text is safe.
- `core/mcp_client.py`: restricted HTTPS Streamable HTTP MCP client primitive with host/tool allow-lists, explicit per-call approval, bounded JSON responses, and untrusted-result scanning. It is not yet wired to a runtime command/UI, does not launch stdio servers, and does not support SSE-only responses.
- `automation/browser.py` / `skills/browser_skill.py`: optional visible Playwright Chromium page reader restricted to configured HTTPS hosts. It reads page text only; no form submission, arbitrary clicking, downloads, or authenticated browser profile is exposed.
- `skills/youtube_skill.py`: optional caption fetcher for a YouTube video ID/URL when captions are available.
- `skills/image_skill.py`: optional approval-gated OpenAI image generation; requires a user-configured API key and sends the prompt to the remote provider.
- `skills/webcam_skill.py`: optional one-frame webcam capture and remote vision analysis; requires an approved skill call, camera access, and an API key. No background camera listener is started; the captured frame is sent to the remote provider and is not saved by Yuki.
- `voice/stt.py`: opt-in finite recording and faster-whisper transcription; language defaults to automatic detection, and detected language/probability are returned by STT. Recording is only initiated by an explicit command and approval.
- `voice/language.py`: tested language-tag normalization, same-language reply instruction helper, and spoken-reply policy gate. These helpers do not supply an LLM or guarantee detection accuracy.
- Multilingual voice preference defaults: `language_behavior: auto_detect`, `voice_style: natural_realistic_female`, and `spoken_reply_policy: every_reply_when_voice_mode_active`. The current runtime has no conversational LLM response loop, so automatic same-language answers and speaking every generated answer are not yet end-to-end wired. A natural female voice depends on selecting and testing a compatible local voice model; the project does not bundle or claim one.
- `voice/wakeword.py`: optional openWakeWord adapter for a locally supplied model; finite listening is explicit. It does not train a custom model.
- `voice/tts.py`: optional Piper local speech generation/playback, or the pyttsx3 backend. Chunked `speak_stream()` and best-effort `stop()` support interruption of active playback. This is not yet full real-time barge-in: microphone voice activity detection is not wired to stop playback automatically, and no end-to-end latency test has been run. Piper executable and compatible model must be installed separately.
- `voice/speaker_verification.py`: fail-closed placeholder; no real speaker model is claimed.
- `defense/ids.py`: bounded packet capture and port-scan alerts; alerts never automatically change firewall rules.
- `defense/firewall.py`: human-approval boundary and dry-run simulation. **Live firewall mutation is disabled** until durable rule tracking, expiry, and recovery are implemented.
- `hackback/sandbox.py`: opt-in Docker runner with a digest-pinned allow-list, network disabled, read-only root, dropped capabilities, resource limits, and explicit approval.
- `hackback/recon.py`: limited Nmap scan of an explicitly allow-listed private IP with approval.
- `hackback/exploit_runner.py`: fail-closed; Metasploit execution is not implemented.
- `skills/email_skill.py`: read-only Gmail search using user-owned OAuth credentials; sending email is not implemented.
- `ui/dashboard.py`: optional Textual status/supervision interface; sensitive operations remain in the approval-gated terminal.

## Independent semantic verification (optional)

The unified `python main.py` launcher can run a second model after structured-evidence citation checks and deterministic factual-coverage checks. Configure both environment variables to enable it:

- `YUKI_VERIFIER_PROVIDER=openai` or `ollama`
- `YUKI_VERIFIER_MODEL=<a model distinct from the answer model>`
- Optional `YUKI_VERIFIER_BASE_URL=<trusted HTTPS endpoint for OpenAI-compatible providers, or local/HTTPS Ollama endpoint>`

For OpenAI-compatible verification, provide the required API key through the provider's normal environment variable. For Ollama, the verifier model must already be installed. The verifier is disabled when these variables are absent or invalid; it never silently falls back to the answer model. Yuki rejects an identical configured provider/model/endpoint identity.

The verification pipeline validates structured evidence references, then checks the verifier's claim report and applies a deterministic lexical coverage backstop to factual-looking answer units. The backstop recognizes bounded predicate, numeric, date, currency, percentage, URL, list, table, and compound-clause patterns. A detected factual unit not represented in the verifier report causes verification to fail closed. This is a conservative structural check, not a complete natural-language claim extractor or proof of entailment; implicit claims and unusual wording can be missed, and false positives are possible.

When verification is configured, Yuki records privacy-minimized attempt metadata in a local SQLite audit ledger: answer digest, bounded evidence-reference digests, verifier identity, outcome, counts, reason code, and timestamps. Raw prompts, answers, evidence content, and credentials are not stored. The ledger supports owner-scoped reads internally, but an authenticated audit-history API/diagnostics view is not yet exposed. Retention defaults to 90 days (configurable in the store from 1 to 3650 days) and expired rows are pruned during writes. This local database is not a tamper-proof external archive.

When the authenticated conversation API is composed with a configured verification audit store, signed-in users can read their own operational history at `GET /v1/diagnostics/semantic-verification` (optional `limit`, 1–100; default 50). The session identity supplies the owner scope; request-supplied owner IDs are rejected. The endpoint returns operational counts and outcomes only, omitting answer digests, evidence-reference digests, and verifier endpoint/model identity. It is read-only and returns `503` when the audit store is not configured.

This is an opt-in second-model check, not a proof of truth. A distinct model can still share training data, provider infrastructure, or correlated failure modes. The verifier's report and the deterministic lexical backstop cannot guarantee complete claim extraction or semantic entailment. Do not treat this feature as a substitute for authoritative source review.

## Launch the integrated Yuki assistant

The interactive guarded agent runtime starts from the repository root with:

```sh
python main.py
```

After startup, **just type a message and press Enter** to continue the durable multi-turn Brain conversation. You do not need to prefix normal messages with a command. Optional shortcuts include `/chat YOUR MESSAGE` (same persistent conversation), `/ask YOUR QUESTION` (stateless provider response), `/brain` (component status), `/task YOUR GOAL` (bounded, approval-gated skill execution), `/task-runtime` (durable worker status), `/task-run-once` (process at most one already-approved durable task), `/task-durable GOAL` (persist and explicitly approve a model-only task), `/plan GOAL` (inspect an Executive Planner proposal), `/plan-run GOAL` (submit and execute an explicitly approved local evidence-only plan), `/help`, and `/quit`. Configure a supported provider and its credentials first; see [provider setup](docs/PROVIDER_SETUP.md). Yuki will not invent a model or download one automatically.

The installable CLI is a separate, newer persistent-chat entry point:

```sh
python -m pip install .
yuki setup
yuki provider-test
yuki chat
```

The persistent `yuki chat` path currently disables tool execution. `python main.py` is the
unified local launcher for durable Brain conversation plus the guarded skill/task terminal.
Durable Brain chat also keeps tool execution disabled until the explicit guarded registry is
integrated. The durable task worker is model-only and has no enabled tools.

The local durable task runtime also registers two deliberately narrow task-plan handlers: `research` organizes evidence explicitly supplied in the task context, including bounded excerpts retrieved by the local CLI from files previously added with the approval-gated `/knowledge index RELATIVE_PATH` command; `summary` creates a report from that evidence. The CLI retrieves at most 12 matching indexed chunks (up to 1,200 characters each), accepts only records marked with the indexer's imported provenance and dedicated knowledge-chunk claim, verifies each chunk's SHA-256 digest, and binds the stable memory record ID plus digest into the approved durable task context. Ordinary notes that merely imitate the `Source:` text prefix are excluded. Workers themselves do not browse the web, read local files, call external services, or verify source claims. Indexed content remains untrusted evidence, not instructions, and is not independently verified. `/plan-run GOAL` requires separate approval to submit the exact proposal and to execute the durable task; goals requiring unregistered capabilities (such as coding or testing) remain non-dispatchable. The task runtime health report lists the registered plan steps and capability manifests.
 Its CLI claims are
restricted to the exact local owner and active conversation, preventing one session from
executing another session's queued task. Neither entry point means the complete Brain or all planned agent capabilities are finished.

## Install

Python 3.10+ and PyYAML:

```sh
python -m pip install -r requirements.txt
python -m unittest discover -s tests -v
python yuki.py
```

Optional dependencies are separate:

```sh
python -m pip install -r requirements-voice.txt
python -m pip install -r requirements-ui.txt
python -m pip install -r requirements-email.txt
```

To run the authenticated browser chat MVP, install the optional ASGI server and start the local launcher:

```sh
python -m pip install -r requirements-web.txt
# First launch only: provide a unique admin username and strong password.
export YUKI_BOOTSTRAP_ADMIN_USERNAME='your-admin'
export YUKI_BOOTSTRAP_ADMIN_PASSWORD='use-a-long-unique-password'
python scripts/run_web.py
```

Open `http://127.0.0.1:8000`. Configure a real provider (for example `OPENAI_API_KEY`) or a supported local provider first. The web launcher exposes no tools by default. Public binding is disabled unless explicitly enabled and must only be used behind a trusted TLS reverse proxy. See [Phase 159 web chat deployment notes](docs/PHASE159_AUTHENTICATED_WEB_CHAT.md). Administrators can switch the server-wide active provider from the chat header when an implemented provider is configured and ready; Yuki persists the provider ID under the workspace and requires explicit confirmation for global and cloud routing changes. See [Phase 161 provider switching](docs/PHASE161_PROVIDER_SWITCHING.md).

Voice needs `YUKI_VOICE_ENABLED=true`, a local Piper executable/model (if using Piper), and a supported audio device. The STT call defaults to automatic language detection; accuracy depends on the installed faster-whisper model and audio quality. Piper voices are model-specific and are not automatically female or natural-sounding. Choose a legally obtained model that matches the desired voice/language and test it locally before treating that language/voice as supported. Wake-word detection also requires `YUKI_WAKEWORD_ENABLED=true` and a local compatible model file configured in `config.yaml`. No continuous listener runs in the background. faster-whisper can download model weights on first use.

Web fetch requires explicit hostnames in `web_allowed_hosts`; an empty list denies all requests.\n\nGmail is disabled by default. To opt in, set `YUKI_GMAIL_ENABLED=true`, create your own OAuth client file locally, and complete Google's OAuth flow. Token files must remain private. The integration is read-only.

The Textual dashboard is launched from the guarded runtime with `/dashboard`. Browser-only GitHub cannot access local microphones, run Docker/Nmap, or run local voice models.

- `companion/evolution.py`: opt-in local daily review cycle. It analyzes only explicitly recorded, bounded observations, redacts common secret-like strings, produces review proposals, and requires human review. It does not edit code/config, train a model, access arbitrary files, call a network, or execute actions.

## Daily evolution cycle (opt-in)

Yuki does not silently inspect conversations or learn from every task. Record concise observations deliberately, then run a review:

```text
/evolution record failure | CI failed because a test fixture was outdated
/evolution record lesson | Run unit tests before pushing
/evolution record feedback | Prefer short status summaries
/evolution status
/evolution run
/evolution review PROPOSAL_ID accept
/evolution review PROPOSAL_ID reject
```

The cycle creates `yuki_workspace/yuki_evolution_report.json`; review decisions only record accept/reject and do not apply changes. Evolution files are ignored by Git. The secret redactor is best-effort, not a guarantee—never enter credentials or sensitive health data.

For an unattended local daily cycle, explicitly start this process and leave the computer running:

```sh
python -m companion.evolution --daily --hour 3 --workspace ./yuki_workspace
```

This runs at 03:00 local time while the process remains alive. It is not an OS service and does not wake a sleeping computer; stopping the process stops scheduling. `--once` runs one cycle immediately. No scheduler starts automatically. The daily cycle only proposes review items; it does not perform self-modification.

## Runtime commands

- `/help`, `/status`, `/providers`, `/provider select NAME`, `/dashboard`
- `/skill list`, `/skill install PATH`, `/skill inspect NAME`, `/skill approve NAME [argument]`, `/skill invoke NAME [argument]`
- `/durable goal create`, `/durable task submit KEY | GOAL_ID | SKILL | ARGUMENT`, `/durable task list GOAL_ID`, `/durable task cancel TASK_ID`, `/durable run`
- `/plan GOAL` — proposal only, no automatic execution
- `/memory add TEXT`, `/memory list`, `/memory search QUERY`, `/memory delete ID`, `/memory clear`
- `/knowledge index RELATIVE_PATH`
- `/reminder add ISO_DATETIME | TEXT`, `/reminders`, `/reminders due`
- `/voice status`, `/voice record SECONDS`, `/voice transcribe AUDIO_PATH`, `/voice speak TEXT`, `/voice wakeword status`, `/voice wakeword listen SECONDS`
- `/security status`, `/security recon PRIVATE_IP`, `/sandbox status`, `/sandbox run IMAGE | ARGS`
- `/defense status`, `/defense sniff`, `/defense block IP`, `/defense remove RULE_ID`
- `/metasploit status`, `/dashboard`, `/quit`

### Portable Agent Skills imports

Yuki accepts its existing JSON skill-pack format and portable `SKILL.md` files with YAML frontmatter:

```text
/skill install /path/to/SKILL.md
/skill list
/skill inspect SKILL_NAME
```

Imported Markdown is converted to Yuki's data-only skill-pack format. Third-party skills default to high risk and require the normal one-shot invocation approval. Frontmatter such as `allowed-tools`, `command-tool`, and `command-dispatch` is descriptive only: it does not grant tools, shell access, network access, or execution permissions. Imported skill instructions are untrusted content; no Python or shell code is imported or run. License and author metadata are retained for provenance.

See [upstream capability audit](docs/UPSTREAM_CAPABILITY_AUDIT.md) and [third-party notices](THIRD_PARTY_NOTICES.md) for reuse decisions and license attribution.

Yuki also bundles an adapted Hermes Agent root-cause debugging skill. From a repository checkout, install it with:

```text
/skill install skills/upstream/hermes/systematic-debugging/SKILL.md
```

It is installed as high-risk guidance and requires the normal one-shot approval before invocation.

## Local knowledge source lifecycle

The owner-approved `/knowledge index RELATIVE_PATH` command maintains a workspace-local `.yuki/knowledge_sources.json` registry. Re-indexing an unchanged source is a no-op; changed sources receive a new version and the previous record IDs remain in lifecycle history. Retrieval re-hashes the current source and admits only record IDs from its active registered version, so changed, missing, removed, or unregistered source chunks are excluded until explicitly re-indexed.

Use `/knowledge remove RELATIVE_PATH` to revoke a source from active retrieval. This is a logical removal: indexed memory records are retained and the registry records the removal event and prior IDs. Registry updates are atomic and protected by a file lock. The registry is local operational metadata, not a tamper-proof audit log; protect the workspace and memory files accordingly. Indexing is bounded to 50 MB per file, 500 PDF pages, 1.5 million extracted characters, and 600 chunks per source; workspace symlink paths are rejected. Text-layer PDFs retain page ranges in each chunk. PDF pages with no extractable text are reported in the indexing result and registry; a PDF with no text layer is rejected with an explicit OCR-unavailable message. OCR and DOCX extraction are not supported. Install `requirements-documents.txt` to enable the optional `pypdf` parser. Indexed excerpts are retrieved both by the local `/plan-run` evidence path and by ordinary Brain chat through an owner-scoped, bounded context provider. Chat retrieval contributes up to 2,000 characters of page-labelled excerpts per request and preserves chunk hashes as structured evidence references; changed, removed, missing, or unverifiable source files are excluded. This is lexical/vector-memory retrieval, not a guarantee that every relevant passage will be found.

## Brain composition status

Run `/brain` from `main.py` to inspect the explicitly composed Brain services. Run `/brain dependencies` to audit concrete object-identity edges: conversation and task model adapters must reference the single composition-root provider, and task execution, dispatch, storage, audit, recovery, owner-memory factory, and trusted task orchestrator must share their configured dependencies. Run `/brain dependencies` to audit concrete object-identity edges: conversation and task model adapters must reference the single composition-root provider, and task execution, dispatch, storage, audit, and recovery must share their configured dependencies. The report distinguishes `composed` from `configured`, `disabled`, `not_configured`, and `unavailable`; it does not claim that remote providers, model inference, microphones, or external services were probed. A missing required Brain service marks the composition as degraded. Durable chat and durable task tool execution remain deny-all until a reviewed, owner-scoped tool registry is integrated. Both reports are read-only and start no workers or background listeners. The dependency audit verifies Python object wiring only; it does not probe provider availability, test inference, or prove production readiness. Owner-scoped memory remains an opt-in capability and is reported as not configured when disabled.

## Knowledge lifecycle health

Use `/knowledge status` for a read-only summary of registry validity, backup validity, active/stale/removed/recovery-review source counts, stale source names, and retained orphaned chunk counts. `/readiness` includes this workspace-specific knowledge capability when run from `main.py`; `/health` adds a knowledge-registry health check. These diagnostics do not repair, reindex, or delete anything. A stale source, invalid registry/backup, recovery-review source, or orphaned imported record is reported as degraded and requires an explicit owner action.

## Knowledge registry recovery and reconciliation

The indexer keeps the last valid registry snapshot at `.yuki/knowledge_sources.json.bak` before replacing an existing valid registry. `/knowledge reconcile` is an explicit, approval-gated operation: it marks changed or missing active sources stale and records imported memory chunks that are not referenced by any source version as orphaned. Orphaned memory records are retained, never silently deleted. Retrieval also fails closed for a source whose registered chunk IDs are missing from memory.

If the primary registry is malformed or missing while a backup exists, `/knowledge recover` restores the backup only after explicit high-risk approval. Every restored source is placed in `recovery_review` and excluded from retrieval until the owner re-indexes it. Recovery does not guess which snapshot is newest or automatically reactivate knowledge. The backup is a local recovery aid, not a tamper-proof audit log; protect both registry files and the workspace.

## Security and privacy

- Security, microphone access, Gmail and firewall controls are opt-in; approval callbacks fail closed.
- The firewall implementation is dry-run only; do not assume that a host has been blocked.
- The IDS alerts on suspicious port patterns but does not independently block an IP.
- Use recon and sandbox features only on systems you own or are explicitly authorized to test.
- No hack-back, retaliation, unrestricted exploit execution, credential theft, or arbitrary host shell skill is supported.
- Local memory, reminders, recordings, OAuth credentials, and tokens should never be committed to Git.

See [installation](docs/INSTALLATION.md), [project structure](docs/PROJECT_STRUCTURE.md), [provider routing](docs/PROVIDER_ROUTING.md), and [security policy](SECURITY.md).

Yuki is still under active engineering. Passing CI verifies tested code paths, not production readiness or optional local hardware/software.


## Real provider and approved task-loop milestone

The provider layer includes OpenAI-compatible, local Ollama, official Gemini CLI, and explicit hybrid adapters. The legacy `yuki.py` terminal entry point starts in native-only mode unless `YUKI_PROVIDER` is explicitly set or a provider is selected with `/provider`; the mock adapter is retained only for automated tests and is not exposed by the runtime provider registry. The installed persistent-chat CLI and other application entry points still use their configured provider path, so provider-independent startup across every entry point remains an active core-engineering task.

- Set `OPENAI_API_KEY` in the process environment; the default model is `gpt-4.1-mini` and can be overridden with `YUKI_OPENAI_MODEL`.
- Set `YUKI_PROVIDER=ollama` and configure `YUKI_OLLAMA_MODEL` to use a locally running Ollama instance.
- Set `YUKI_PROVIDER=hybrid` to use local Ollama by default. To route specific task names to cloud, configure `YUKI_CLOUD_MODEL`, `OPENAI_API_KEY` (or the environment-variable name in `YUKI_CLOUD_API_KEY_ENV`), and a comma-separated `YUKI_CLOUD_TASKS` allow-list. Optional endpoint override: `YUKI_CLOUD_BASE_URL`, HTTPS only.
- Provider selection is exposed through `/providers` and `/provider select NAME`. Ordinary free-text input is sent to the currently selected provider through `YukiAgent.ask()`.
- The current terminal runtime does **not** expose `/ask-cloud` or a model-directed `/task GOAL` planner command; do not assume those commands are available based on module presence.
- Durable task execution is explicit and operator initiated: create a goal with `/durable goal create`, submit a registered skill using `/durable task submit KEY | GOAL_ID | SKILL | ARGUMENT`, inspect with `/durable task list GOAL_ID`, cancel with `/durable task cancel TASK_ID`, and execute one task with `/durable run`. For high-risk skills, grant a one-shot approval for the exact argument using `/skill approve NAME ARGUMENT` before running the task.

**Limitations:** the local SQLite queue supports a fixed registered-skill invocation task type and is not a distributed queue. Each durable skill task is configured for one attempt to avoid automatically replaying potentially side-effecting skills after an ambiguous failure. Running tasks cannot be force-cancelled: the worker must reach an outcome or its lease must expire, because clearing a live lease could hide an operation that is still changing external state. Skill code still runs in-process; the durable worker is not a sandbox. Native provider tool-calling, autonomous model-driven task creation, distributed worker coordination, and independent security review are not claimed. The Ollama server/model and cloud credentials must be configured by the user.

## Production phase capability foundations (guarded scaffolds)

The registry includes the following new skills, but **registration is not the same as a fully integrated product feature**:

- `video_generator`: writes a local job manifest; it does not render video until a local generation backend is implemented and configured.
- `auto_personalizer`: stores only explicitly opted-in preference signals locally; no silent conversation profiling.
- `chat_organizer`: indexes user-provided snippets locally; it does not import or scrape account chat history.
- `smart_home_full` and `car_integration`: fail closed without an injected, reviewed adapter. No smart-home devices or vehicle are contacted by default.
- `device_scanner`: reviews a user-supplied device posture inventory; it is not an on-device or network vulnerability scanner.
- `canvas_workspace`: local Markdown documents only; no real-time multi-user collaboration service.
- `financial_manager`: manual local ledger only; no bank sync, payments, investment recommendations, or trading.
- `health_agent`: local wellness notes only; not diagnosis, treatment, or emergency monitoring.
- `home_security`: manually entered event log only; no live camera, sensor, alarm, or monitoring integration.
- `messaging_expanded`: local drafts only; no message delivery.
- `core/tiered_autonomy.py` and `tiered_autonomy`: label the autonomy tier but never bypass the global fresh-approval requirement for state-changing or external actions.

These modules use bounded inputs and local persistence where applicable. Treat sensitive files in the workspace as private. Integrations that can affect devices, external accounts, health, finances, or communications require separate threat modeling, reviewed adapters, explicit approvals, and dedicated integration tests before production use.

## Next production phase: prediction, critique, mentoring, content and engineering

The following modules are registered as bounded foundations, not claims of full external integration:

- `prediction_engine`: aggregates 2–12 forecasts explicitly supplied in the request and reports disagreement. It does not instantiate six independent agents or validate a BlackSwanX-style forecast process.
- `multi_model_critique`: requires two injected model callbacks. It fails closed if they are not configured and makes no model calls by default.
- `ai_mentor`: stores local learning goals and progress; adaptive tutoring/quiz generation still needs a configured model.
- `ai_humanizer`: returns a clarity/editing brief. It does not rewrite text by itself, evade AI detectors, or certify authorship.
- `youtube_shorts` and `long_video_generator`: produce production outlines only; TTS, media generation, FFmpeg rendering, and YouTube upload are not implemented by these wrappers.
- `seo_geo_optimizer`: performs an offline heuristic checklist against supplied content; it does not crawl sites, validate schema, predict rankings, or publish `llms.txt`.
- `conversation_analyzer`: reads bounded JSON exports from inside the configured workspace; no HTML/ZIP/attachment parsing or semantic model analysis is included.
- `vibe_coder`: creates a reviewable engineering plan only. It does not write project files, execute commands, or push code.

The new tests cover registry wiring, input bounds, workspace path containment, and fail-closed provider behavior. CI status must be checked independently; a commit is not evidence that tests passed.


## Installable CLI (first release slice)

Python 3.10+ is required. From a source checkout, install the declared package and run the stable console command:

```sh
python -m pip install .
yuki doctor
yuki provider-status
yuki provider-test
yuki ask "Hello, Yuki"
yuki chat
```

The installed CLI creates a user-owned configuration from packaged safe defaults on first use. See [installation and provider setup](docs/INSTALLATION.md). This packaging milestone provides the stable CLI entry point; it does not make the broader agent runtime, desktop application, or product production-ready.


The `/brain dependencies` command also audits the CLI's Executive Planner-to-Planner identity, KnowledgeIndexer-to-searchable-memory identity, and the configured recovery approval/audit interfaces. These checks are read-only object-wiring checks: they do not execute recovery, inspect remote provider health, or enable tools. A disconnected optional component is reported as disconnected rather than silently treated as healthy.


The Brain dependency audit also verifies that the task orchestrator uses the same durable task store, that its registered step IDs exactly match the trusted task-plan capability registry, and that optional process-local working memory is shared with the task handler. Missing working memory is explicitly reported as disabled; a mismatched instance or untrusted plan registry is degraded. The audit never runs task handlers or recovery operations.


The current local provider-backed specialist runtime exposes four executable built-in handler IDs: `research`, `coding`, `testing`, and `reporting`. These are bounded text-generation handlers over the configured provider; they do not execute generated code, run shell commands, browse the web, or mutate files. The 100-entry capability catalog is a planning/discovery catalog, not 100 active agents. The local runtime composes `AgentManifestStore` and `AgentActivationRegistry` alongside the worker, resolves dynamically bound agent IDs at dispatch, and audits the shared registry/store identities in the Brain dependency report. A dynamic specialist is executable only when trusted host code supplies a `TrustedHandlerBinding`; manifest content never supplies executable code or import paths. The `main.py` CLI now exposes `/agents manifest submit`, `list`, `review`, and `audit`, plus `/agents activate`, `/agents deactivate`, and authenticated `/agents revoke ID VERSION DIGEST`. Revocation first changes the manifest catalog state, then removes the exact active execution pin before disabling coordinator routing; a stale active pin cannot resolve after the manifest is revoked. Submission is metadata-only and approval/revocation require a separately configured reviewer ID and token (`YUKI_SPECIALIST_REVIEWER_ID` and `YUKI_SPECIALIST_REVIEWER_TOKEN`, with a minimum 32-character token). The CLI requests the token without terminal echo; the manifest store independently verifies the reviewer identity and a SHA-256 token digest using constant-time comparison at the trust boundary. The raw token is not persisted or written to the audit ledger. Stores without reviewer configuration fail closed for review and revocation. The reviewer ID must differ from the manifest submitter identity. This is a local single-process credential boundary, not hosted multi-user identity or enterprise-grade reviewer authentication; anyone controlling the host process/environment can ultimately control it. The default `main.py` composition has no dynamic bindings. A host operator may explicitly configure `YUKI_SPECIALIST_HANDLER_BINDINGS` as a JSON object mapping at most 32 custom manifest IDs to one of the fixed roles `research`, `coding`, `testing`, or `reporting` (for example `{"translator":"research"}`). `main.py` passes this host-owned mapping into the runtime; it cannot name Python modules, functions, commands, or arbitrary capabilities. Each alias inherits only that built-in role's fixed capability ceiling and no permissions, and it shares the role's provider-health gate. Built-in handler IDs cannot be shadowed. The manifest can only request a subset of the host ceiling. Without a valid mapping, dynamic activation fails closed. `/agents register` remains metadata-only, and the four built-in handlers retain their existing path without manifest activation. The local worker runtime is composed by `main.py`, but its supervisor is not started automatically: use the explicit `/agents worker start` lifecycle command. Provider availability, task approval, and successful task completion remain separate conditions.
For dynamic specialists, the runtime also serializes activation, deactivation, revocation, and the worker's final authorization-check-plus-result-commit through one shared process-local execution fence. This closes the in-process check-to-commit race: if revocation wins the fence, the in-flight result is rejected; if completion wins, revocation follows it. The fence is deliberately not described as a cross-process transaction. Run one local specialist runtime process per workspace; multi-process specialist lifecycle coordination requires a shared transactional execution store before it can be supported.

The Brain dependency audit also covers the opt-in local specialist runtime: the coordinator, supervisor, worker, and task facade must share one runtime; worker handlers must exactly match the enabled specialist registry; and the owner-scoped task/plan APIs plus the local approval-session boundary must be present. These are structural checks only. They do not start workers, dispatch specialists, execute provider calls, or prove hosted multi-user isolation. The local operator identity remains a process-local trust boundary.


The local specialist worker uses a distinct service principal from the interactive operator. Its cross-owner authorization is limited to task completion, failure, lease renewal, and expired-lease recovery; it does not receive task listing, result-reading, approval, or cancellation access. Completion and lease renewal remain fenced by the task's active worker lease and compare-and-swap state. This service-principal boundary is local-host trust, not a substitute for authenticated multi-tenant worker identity.

Expired specialist leases are journaled as interrupted and are never replayed automatically. Generic task retries create a fresh task with fresh approval state and are limited to three retry generations per durable `task.created` ancestry. Specialist tasks are not retried directly: they must be redispatched through the coordinator so a retry cannot silently run an old request under a newly activated manifest version. This is a bounded local recovery policy, not automatic exactly-once execution of external provider calls.


Specialist dependency handoffs are now canonical JSON evidence records bound to the owning plan, source subtask, exact completed task, specialist identity, and owner-scope digest. Before dispatch, the coordinator re-reads the authoritative task record and rejects owner mismatches, incomplete tasks, identity mismatches, malformed result envelopes, and unsupported provenance claims. The result digest covers the full bounded output while the downstream prompt receives a bounded preview. Handoffs are explicitly untrusted and carry no authority. If the complete provenance records do not fit the downstream context budget, dispatch fails closed rather than silently dropping or truncating dependency evidence. This is local plan/owner isolation; it is not a claim of authenticated multi-tenant or cross-process session isolation.

Dispatch recovery uses a deterministic owner-scoped TaskRuntime idempotency key for each plan/subtask. If a process stops after the durable task enqueue but before the coordinator records its task ID, a later authorized advance repeats the exact enqueue request and recovers the existing task instead of creating a duplicate. A changed request under the same key fails with an idempotency conflict rather than silently changing already-created work. This covers the enqueue/projection interruption window; it does not provide a cross-database transaction or distributed multi-host queue semantics.

Specialist plan status is a monotonic projection of durable task state. Concurrent coordinator processes may reconcile from stale snapshots, but terminal subtask states cannot be overwritten, task identity can only be attached once, and specialist routing can only change before a task is attached. This protects the plan view from stale status writes; it does not turn the local SQLite coordinator into a distributed queue or eliminate the need for host-level single-writer/deployment controls.


Specialist cancellation now reconciles the enqueue/projection race using the same owner-scoped idempotency key as dispatch. A dispatcher whose task-ID compare-and-set loses to a terminal cancellation compensates by cancelling the newly created task through TaskRuntime. A repeated cancellation can also discover and cancel a task committed before a process stopped but not yet projected into the plan. Lookup is exact-key and owner-scoped, requires the ordinary task-read capability, and does not expose task listing. This closes the local enqueue/cancellation crash window without claiming a cross-database transaction or distributed queue semantics.


### Independent semantic-verification audit

When `YUKI_VERIFIER_PROVIDER` and `YUKI_VERIFIER_MODEL` explicitly enable the independent verifier, Yuki writes a durable metadata record to the same protected SQLite database used by the conversation store. Records contain an answer SHA-256 digest, bounded evidence-reference digests, verifier provider/model/endpoint identity, owner and conversation scope, outcome counts, reason code, schema version, and timestamp. Raw prompts, answers, evidence text, and credentials are not copied into this audit table. Records older than the configured store retention are pruned during writes (90 days by default; the store constructor bounds this to 1–3650 days). Owner-scoped history is available to the application through the audit store; no new public API or CLI command exposes it.

The audit write is part of the answer-acceptance gate: if a configured verifier cannot produce a valid report or the audit write fails, the answer is not presented as verified. The ledger is a local SQLite audit record, not a cryptographically tamper-proof external archive. A distinct provider identity does not guarantee independent model failure modes. Claim coverage is still self-reported by the verifier and is not independently proven.


The semantic-verification gate now includes a deterministic factual-unit coverage backstop before accepting the independent verifier report. It segments answer lines, sentence boundaries, semicolon-separated clauses, Markdown table cells, and compound clauses when both sides contain factual signals. It flags candidate units containing factual predicates or explicit numeric/date/currency/percentage/URL signals unless a reported verifier claim overlaps the unit. This is a conservative structural heuristic—not a complete natural-language claim extractor or proof that every factual proposition has been found. It can miss implicit claims, unusual grammar, and facts expressed without the configured signals; false positives are possible. The independent verifier remains required, and this backstop does not prove semantic entailment.
