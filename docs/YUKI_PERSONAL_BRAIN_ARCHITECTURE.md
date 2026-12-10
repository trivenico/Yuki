# Yuki Personal Brain Architecture

## Product intent

Yuki is a private, single-owner personal assistant: one coherent assistant with many specialized capabilities. The JARVIS analogy is a product direction for continuity, usefulness, context awareness, and controlled action—not a claim of human-level intelligence or unrestricted autonomy.

The brain is a set of bounded, inspectable services around the existing Yuki core. It is not one giant prompt, one oversized model context, or 100 independent agents competing for attention.

## Design principles

1. **One identity, many specialists.** The user interacts with Yuki. Specialist agents are internal workers selected for a bounded task; they do not create competing user-facing identities.
2. **Attention is scarce.** Retrieve only context that is relevant to the current task, rank it, cap it, and disclose when useful context was omitted or unavailable.
3. **Memory is not authority.** Memory can inform a recommendation but cannot grant permissions, override policy, or authorize an action.
4. **Explicit consent and ownership.** Memory categories, retention, deletion/export, and cross-device sync require owner-controlled policy. Sensitive content is not silently promoted to long-term memory.
5. **Plan before acting.** Separate understanding, planning, approval, execution, and verification. Consequential actions use existing capability checks and approval gates.
6. **Fail closed, degrade gracefully.** Core local workflows remain available without a model. Missing memory or provider services must not be disguised as success.
7. **Evidence over anthropomorphism.** Measure retrieval quality, task completion, latency, reliability, and safety. Do not claim that Yuki thinks, learns, or understands like a human.

## Memory retention and deletion

Memory expiry is metadata, not an automatic deletion trigger. The authenticated
retention preview returns bounded status metadata without exposing memory text
or changing stored entries. Cleanup accepts only an explicit owner-selected set
of memory IDs and a dedicated confirmation value. The store rechecks each
selected entry's expiry while holding its write lock immediately before saving;
entries that are missing, active, or have no expiry are retained and counted as
skipped. The API audit records counts and keyed ID digests, never memory text.
This is a local-store cleanup primitive, not a distributed retention scheduler:
a multi-host deployment must move the operation to a shared transactional
backend with appropriate concurrency control.

## Cognitive layers

| Layer | Responsibility | Yuki boundary |
|---|---|---|
| Identity and relationship | Stable assistant identity, owner preferences, communication style | Owner-scoped settings and consent; never infer identity from untrusted content |
| Sensory/input adapters | Text, voice, files, desktop events, approved integrations | Normalize source, timestamp, provenance, and permissions before core processing |
| Attention and context selection | Decide what matters now and how much context to spend | Bounded retrieval, relevance ranking, recency/importance signals, per-source limits |
| Working memory | Short-lived state for the active conversation/task | Request/task scoped, TTL-bound, not silently persisted as long-term memory |
| Episodic memory | Owner-approved events and prior task outcomes | Provenance, timestamps, retention, correction, export and deletion |
| Semantic memory | Stable facts, preferences, concepts and relationships | Explicit categories, confidence/provenance, conflict handling and freshness |
| Procedural memory | Approved workflows, reusable routines and skills | Versioned, reviewed, permission-declared, integrity checked; never execute arbitrary imported skills |
| Executive function | Intent classification, decomposition, scheduling, specialist selection | Deterministic policy and workflow services remain authoritative; model suggestions are untrusted |
| Specialist network | Domain workers for coding, research, calendar, files, operations, etc. | Least privilege, scoped task leases, budgets, deadlines, audit and isolated workspaces |
| Action and motor layer | Tool execution and external side effects | Existing guarded tool runtime, approvals, idempotency strategy, cancellation and reconciliation |
| Reflection and learning | Evaluate outcomes and propose memory/skill improvements | Proposals only; owner approval for durable changes; no autonomous policy mutation |
| Health and self-monitoring | Detect provider, memory, worker and integration degradation | Observable health, explicit degraded state, bounded diagnostics and operator controls |

## Memory model: remember without overloading

Memory is divided by purpose, not dumped into every model request.

- **Working:** active turn and task state; short-lived and automatically expires.
- **Episodic:** selected owner-approved events, decisions, and outcomes.
- **Semantic:** stable preferences and facts with provenance and freshness.
- **Procedural:** reviewed instructions and routines with version, permissions, and test evidence.
- **Reference:** user-provided files and connected sources; indexed separately and fetched only when relevant.

Every durable memory item should carry a stable ID, owner scope, category, source/provenance, created/updated timestamps, confidence or verification state where meaningful, retention policy, and deletion/export semantics. Corrections should supersede stale facts rather than create silent contradictions.

Do not store raw conversation history as a substitute for memory curation. Do not infer that a fact is safe to retain merely because it appeared in a conversation. Secrets, credentials, and highly sensitive content must not enter general memory.

## Attention and context budget

Context selection is a first-class service. A request receives a fixed budget divided among system policy, current conversation, task state, retrieved memory, and tool evidence. Defaults must be conservative and configurable by deployment. The conversation service now selects a contiguous recent history suffix under a 24,000-character default budget and a 126-message ceiling. It drops older history first, never truncates a message, and never trades mandatory system policy for more history. Oversized recent messages stop selection rather than creating gaps in the retained timeline.

Selection order:
1. Mandatory system policy and active authorization state.
2. Current user request and immediate conversation context.
3. Active task state and required tool evidence.
4. Small number of high-relevance, owner-consented memories.
5. Additional reference material only when the task requires it.

Never evict mandatory policy or authorization state to fit more memories. Truncate or omit low-ranked context before increasing the budget. Track token/character usage, retrieval latency, source mix, and omission counts without logging private content by default.

## Executive loop

1. **Perceive:** normalize the request and source metadata.
2. **Understand:** derive a typed intent hypothesis and uncertainty; ask one focused clarification when necessary.
3. **Attend:** retrieve bounded relevant context under owner consent.
4. **Plan:** create a typed plan with steps, dependencies, budgets, deadlines, and required capabilities.
5. **Authorize:** check the current owner/session permissions and obtain explicit approval when policy requires it.
6. **Delegate:** route only bounded subtasks to eligible specialists; pass minimum necessary context.
7. **Execute:** use guarded tools and durable task state; propagate cancellation and enforce deadlines.
8. **Verify:** inspect actual outcomes, tests, provider receipts, and state transitions.
9. **Communicate:** present concise results, uncertainties, and decisions needed.
10. **Reflect:** create optional memory/skill improvement proposals; do not silently alter policy or durable memory.

A model may suggest intent, plan, or specialist routing. Yuki's deterministic services validate those suggestions and remain the source of truth.

## Specialist network: 100 capabilities, not 100 always-running agents

The target of 100 specialists is a catalog of task capabilities, not 100 resident model processes. The current executive proposal layer composes the deterministic planner with that catalog: it emits a bounded dependency graph and descriptive candidate capabilities, but candidates remain catalog-only and explicitly non-dispatchable. Runtime registration, trusted authorization, approval, and task dispatch remain separate operations in the existing specialist coordinator. The submission adapter accepts only an intact proposal, revalidates its DAG, converts task requirements into coordinator subtasks, and calls the coordinator's authorized plan-submission operation only. It never calls dispatch/advance; the coordinator independently enforces owner authorization, specialist capability matching, task approval, and runtime permissions. Specialists should be loaded on demand and grouped into domains such as personal operations, knowledge/research, communication, planning, engineering, files/data, device/desktop, and system health. Specialist dispatch also has a per-advance burst budget (`max_dispatch`, bounded by the coordinator's configured subtask ceiling). It limits newly enqueued tasks in one authorized call; remaining eligible tasks stay pending for a later authorized advance. Existing runtime tasks are reconciled, not replayed. This is a dispatch-count limit, not a token, monetary, or wall-clock execution budget. Each subtask may also carry an explicit integer priority from 0–100 (default 50). Within a dispatch cycle, ready work is considered in descending priority order with a stable subtask-ID tie-break; dependencies remain mandatory. Priority is scheduling metadata only: it cannot grant permissions, bypass approval, or override safety policy. It is supplied by the trusted plan submitter rather than inferred from arbitrary task text. Subtasks may also declare an optional timezone-aware ISO-8601 `deadline_at`. Among ready tasks, earlier absolute deadlines sort first; priority breaks equal-deadline ties, and tasks without deadlines follow deadline-bearing work. This is deterministic deadline ordering, not a promise that work will finish before its deadline. Yuki does not infer deadlines from untrusted task prose.

Each specialist manifest must declare:
- stable specialist and version IDs;
- purpose, allowed task types, and explicit exclusions;
- input/output schema and maximum payload;
- required capabilities and data scopes;
- allowed tools and whether approval is required;
- execution budget, deadline, concurrency and retry policy;
- memory access policy and retention behavior;
- cancellation, recovery, audit and evidence requirements;
- evaluation suite and promotion status.

A specialist is not eligible merely because it exists in the catalog. It must be approved, available, within budget, and authorized for the current owner/task. Avoid recursive delegation unless a bounded workflow explicitly permits it.

## Open-source reuse strategy

Reuse proven components at narrow seams rather than importing a second application runtime:

- Typed contracts and dependency injection: study Pydantic AI patterns.
- Durable state, checkpoints, interrupt/resume and human approval: compare LangGraph patterns with Yuki's workflow engine.
- Memory lifecycle and recall: study Letta's memory concepts.
- Retrieval pipelines and evaluation: study Haystack and established IR metrics.
- Local model routing and hardware-aware inference: study OpenJarvis and Ollama patterns.
- Tracing and evaluation: study Langfuse-style trace/evaluation separation.

Before copying code, pin the exact upstream commit, verify repository and per-file licenses, inspect transitive dependencies, preserve notices, run security review, and add an adapter/conformance test. Architecture ideas may be independently reimplemented; source code must not be copied from incompatible or unclear-licensed paths.

## Proposed internal contracts

The first implementation should define narrow interfaces, not a monolithic Brain class:

- `ContextAssembler.assemble(request, task_state, policy, budget) -> ContextBundle`
- `MemoryRetriever.search(owner_id, query, filters, limit) -> RankedMemory[]`
- `MemoryWriter.propose(owner_id, candidate, provenance) -> MemoryProposal`
- `IntentResolver.resolve(request, context) -> IntentHypothesis`
- `PlanValidator.validate(plan, capabilities, budgets) -> ValidatedPlan`
- `SpecialistRouter.select(plan_step, eligible_manifests) -> SpecialistSelection`
- `OutcomeEvaluator.evaluate(task, evidence) -> OutcomeAssessment`

Contracts must be typed, versioned, bounded, and testable with fake adapters. Avoid embedding database, provider, or tool execution logic inside these interfaces.

## Delivery sequence and acceptance gates

### Phase 1 — Context and memory correctness
- Rename or document lexical retrieval accurately; `core/vector_memory.py` currently uses token overlap, not vector embeddings.
- Benchmark current lexical search on a fixed owner-supplied dataset.
- Add a retrieval adapter contract and compare an optional embedding backend without changing the default.
- Add memory provenance, retention, correction, and deletion/export acceptance tests.
- Add a context budget estimator and tests that mandatory policy is never displaced.

### Phase 2 — Executive loop
- Define typed intent and plan schemas.
- Validate plans against manifest capabilities and existing approval policy.
- Route one bounded task to one specialist; add delegation only after single-worker recovery is proven.
- Persist every state transition and propagate cancellation end-to-end.

### Phase 3 — Personal continuity
- Add owner-controlled preference and episodic memory flows.
- Add explicit memory review and correction UI.
- Add approved local integrations incrementally (files, calendar, email, desktop) with least privilege and visible status.
- Keep proactive suggestions opt-in, rate-limited, and dismissible.

### Phase 4 — Evaluation and controlled improvement
- Build task suites for recall, planning, specialist routing, task completion, privacy, and cancellation.
- Compare versions against fixed baselines; require evidence before promotion.
- Generate proposed memory/skill updates from verified outcomes; require approval for durable changes.
- Measure latency, cost, failure rate, context usage, and user interruption rate.

### Release gates
- No provider/model is required to start the core app.
- No memory is injected without owner consent and strict context limits.
- No model output can grant capabilities or bypass approval.
- No specialist can access data or tools outside its manifest and task scope.
- Cancellation and uncertain side effects have tested recovery behavior.
- All integrations expose connection, permission, health, and failure status.
- End-to-end tests demonstrate the user-facing journey; architecture documents alone do not count as implementation.

## Current reality

This document describes the target architecture. Existing Yuki code already provides pieces of memory, context assembly, specialist manifests, durable workflows, guarded tools, audit, cancellation and recovery. Those pieces are not yet proof of a complete integrated personal brain. The next work should close measurable gaps in small PRs rather than add more disconnected modules.




## Retrieval evaluation integrity

The retrieval benchmark provides owner-judgment-based Recall@k, Precision@k,
MRR, NDCG@k, and hit-rate measurements for lexical and hybrid retrievers.
Reports minimize retained data by storing case identifiers, query digests,
counts, and scores rather than raw queries or memory IDs. The report verifier
checks schema, count/score consistency, aggregate consistency, provenance
labels, canonical ordering, and the content digest before a report is consumed.
A valid digest means the report has not changed since it was generated; it does
not authenticate the retriever, prove the quality of owner-supplied relevance
labels, or certify semantic quality. Benchmark data and evaluator versions
must remain fixed for meaningful comparisons.

## Durable model/tool context reconstruction

A validated completed tool result may be recovered from the execution ledger after
a process interruption. Recovery does not invoke the handler again. When that
result is returned to the model, its bounded tool-result envelope labels
`execution_origin` as `recovered`; a result from the current dispatch is
labelled `dispatched`. Both remain untrusted evidence and carry no authorization
or policy authority.

If a call's completed output is missing, corrupt, or fails identity/checksum
validation, the batch stops at that call. Later calls are marked
`not_dispatched`; they are not invoked. The agent does not send a subsequent
model request for an unresolved batch. Conversation recovery records only
diagnostic ledger-state metadata and a generic interrupted-turn notice; it
never reconstructs a partial assistant/tool transcript as a completed answer.
A recovered conversation is not automatically resumed. A new explicit request
may use validated durable results only through the normal execution identity,
context validation, and guarded dispatch path.

## Owner-scoped memory integration status

The conversation service now accepts an explicit `memory_for_owner(owner_id)`
dependency. It resolves that facade only after authenticated conversation
ownership, optimistic-version, interrupted-generation and replay checks. Memory
retrieval is consent-gated, bounded by the model system-prompt budget, and fails
closed before the user turn is persisted if retrieval cannot be completed safely.

`core/owner_scoped_memory.py` provides an opt-in local single-host provider:
each authenticated owner ID maps to a deterministic opaque filename and a
profile-specific OS-keyring account derived from a stable installation identity; the store is AES-256-GCM encrypted and
session consent is reset when the provider is restarted or its session is
cleared. Raw owner IDs are not written into filenames. Missing keyring or
encryption dependencies cause the provider to fail closed. The API and desktop
runtime expose injection seams, but production bootstrap must deliberately
instantiate and pass this provider; it is not silently enabled by default.

This provider is not a multi-host storage solution. A horizontally scaled
deployment must replace it with a shared transactional encrypted store and
distributed ownership/lease semantics before enabling persistent memory across
instances. The provider's unit tests use a fake encrypted-store subclass to
exercise isolation without requiring an OS keyring in CI; production encryption
is provided by `EncryptedMemoryStore`.


## Authenticated memory management lifecycle

When an owner-scoped memory provider and the specialist audit ledger are both
configured, the runtime exposes `/v1/memory`. The API derives the owner only
from the verified bearer session; request bodies and query parameters cannot
select another owner. The API supports bounded listing, explicit JSON export,
session-scoped write/context consent, correction, individual deletion, and
full deletion guarded by the exact `DELETE_ALL_MEMORIES` confirmation value.

Correction continues to require write consent. Deletion is a separate explicit
user action and does not require enabling future writes. Full deletion clears
the encrypted store's entries but retains the encrypted file and key association.
Memory export contains versioned entry data only and never includes encryption
keys or ciphertext. Audit events use the existing append-only specialist audit
hash chain and record action metadata plus SHA-256 owner/entry digests; they
never include memory text. The API is available only when both the owner-scoped
provider and audit store are injected. The SQLite audit ledger remains a
single-host facility.


## Desktop memory controls

The authenticated desktop conversation facade exposes owner-session-checked
operations for memory consent, bounded listing, explicit writes, correction,
single-entry deletion, versioned export, and confirmed full deletion. Each
operation revalidates the live desktop identity; UI callers never supply an
owner identifier. Write and context consent remain session-scoped. Logging out
revokes both forms of consent before the durable conversation runtime closes.
Full deletion requires an explicit `confirmed=True` call and clears entries
without deleting the encrypted store's key association. These desktop facade
operations are local to the already authenticated desktop session; server API
management continues to use the authenticated HTTP API and append-only audit
ledger.


## Native desktop memory review

The PySide6 desktop now has a dedicated Memory tab. It displays at most 50 saved
entries for the authenticated profile, lets the user inspect and correct a
selected entry, delete one entry after confirmation, export the versioned JSON
document, or delete all entries after a separate destructive-action prompt.
A separate session-only toggle controls explicit write/correction consent;
the existing Chat toggle independently controls whether saved memories may be
included in reply context. Neither toggle enables automatic capture.

All UI operations pass through the shared authenticated desktop controller
bridge and its active-operation lifecycle gate. They do not accept owner IDs
from widgets. Memory actions are disabled when logout cleanup is incomplete,
and controls reset on a new login. The export is written only to a user-selected
path; the desktop UI does not upload it or transmit it to a service.


## Memory duplicate suggestions

The local memory store can inspect a bounded recent snapshot and return
deterministic Jaccard token-similarity candidates. Suggestions are scoped to
matching memory categories, return only opaque entry IDs/category/similarity,
and are capped at 100 pairs. The default threshold is 0.85; callers may choose
a threshold from 0.5 through 1.0 and inspect between 2 and 200 recent entries.
This is a review aid, not an automatic consolidation mechanism: it does not
rewrite, merge, rank as authoritative, or delete either memory. Any future
merge workflow must present the candidate pair and proposed replacement to the
owner and require an explicit approval before modifying stored entries.



## Owner-controlled memory review decisions

The authenticated web memory review panel exposes explicit owner confirmation
for an inspected entry. Confirmation is available only while memory-write
consent is enabled, preserves the memory text and stable ID, and records
owner-confirmed provenance with confidence 1.0. The API audit ledger records
the operation outcome and an opaque memory-ID digest; it never records the
memory text. Correction remains an explicit PATCH operation and also requires
write consent.

A review suggestion can be dismissed durably when the owner uses the
encrypted memory backend. Dismissed pair IDs are stored in a separate
AES-256-GCM encrypted sidecar, authenticated with purpose-specific associated
data and the same owner-scoped key; the sidecar contains no plaintext IDs and
uses restrictive file permissions and atomic replacement. Existing memory
ciphertext format is unchanged. Legacy plaintext memory backends fail closed
for durable dismissal rather than writing review metadata in plaintext.
Dismissal is reversible through an explicit owner-initiated restore
operation. The web review panel exposes an Undo dismissal action; it removes
only that pair from the encrypted dismissal set and returns it to the review
queue. A separate authenticated dismissal-history endpoint lists bounded
pair IDs and dismissal timestamps, and the web panel can restore an item from
that history after navigation or restart. History metadata is encrypted in
the same purpose-bound sidecar; no memory text is included. Existing sidecar
payloads migrate on read: legacy pair-only records remain active and are
labelled with an unknown timestamp. Restore requires the same authenticated
owner and encrypted backend, and emits an audit event with opaque pair-ID
digests. Neither dismissal nor
restoration merges, deletes, or resolves either memory. Review candidate
generation filters dismissed pairs after restart. Audit events retain opaque
pair-ID digests, never memory text.


## Time-aware memory metadata

New memory entries may include a finite importance score from 0 to 1 and an
optional timezone-aware ISO-8601 expiry timestamp. Legacy entries remain valid
and default to importance 0.5 with no expiry. Expired entries are excluded from
chat-context retrieval, but remain visible to explicit memory listing, export,
and retention review. The retention inspector reports active/expired state
without deleting or rewriting data; deletion remains an explicit owner action.
Owners may configure encrypted, per-owner default retention periods independently
for notes, preferences, and lessons (1–3650 days, or no default expiry). A
category policy applies only when a new memory is saved without an explicit
expiry; explicit expiry always wins, and policy changes never rewrite existing
entries. Policy metadata is stored in a separate AES-GCM authenticated sidecar
with purpose-specific associated data and restrictive file permissions.
Policy changes are owner-initiated and audited. The defaults are no expiry.

Expiry is metadata, not an automatic purge schedule. Owners may explicitly pin
an entry to protect it from retention cleanup; pins are stored with the memory
record, default to false for legacy entries, and are rechecked under the same
write lock as deletion. A pin does not extend expiry or make the memory trusted.
Only the authenticated owner can change the pin, and cleanup still requires an
explicit selected-ID confirmation. Memory content remains untrusted reference
material and cannot affect authorization or policy.


## Memory provenance and confidence

New explicitly saved memories are tagged `owner_explicit`; a direct owner
correction changes provenance to `owner_confirmed` and records confidence 1.0.
Confidence is optional and bounded from 0 to 1; unknown confidence remains
unknown rather than being fabricated. Imported records may be tagged
`imported`, while historical records without provenance are treated as
`legacy_unknown`. Model-inferred provenance is deliberately not accepted by
the store: conversation content is not silently promoted into durable memory.
Encrypted-store validation applies the same bounded metadata contract.


## Memory contradiction review candidates

The local store can surface bounded, deterministic *possible conflict* candidates
when same-category entries share enough normalized lexical context and exhibit
a narrow conflict signal: changed negation polarity, a small curated set of
opposing terms, or different numeric values. Results contain opaque entry IDs,
category, shared-context overlap, and signal labels only; memory text is not
copied into the candidate record. This heuristic is intentionally incomplete
and may produce false positives or miss paraphrases. It is not semantic
reasoning, truth adjudication, or confidence scoring. It never edits, merges,
deletes, or suppresses either entry. The owner must inspect both original
entries and decide whether either needs correction; no automatic resolution
is permitted.


## Owner-facing memory candidate review

The authenticated desktop conversation facade exposes a bounded review queue
for duplicate and possible-contradiction candidates, plus an authenticated
pair-inspection operation that loads the two original entries by opaque ID.
Candidate summaries remain text-free; original text is returned only when the
owner explicitly opens a pair for inspection in the active authenticated
session. Both operations revalidate the live desktop identity. They are
read-only: opening, inspecting, or ignoring a candidate does not change memory.
An owner may use the existing explicit correction or deletion controls after
review. There is no automatic merge, dismissal write, truth selection, or
background adjudication.
