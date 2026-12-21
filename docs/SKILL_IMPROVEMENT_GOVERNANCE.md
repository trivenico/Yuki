# Skill improvement governance primitives

**Status: authenticated proposal API and launcher composition implemented; candidate activation remains deliberately disabled.**

Yuki needs a safe path for improving skills without allowing an assistant, imported skill, or proposal author to silently modify active capabilities. The recovered proposal subsystem provides the first half of that lifecycle.

## Included primitives

- `SkillImprovementProposalStore`: owner-scoped versioned proposals, immutable audit events, evidence digests, reviewer/author separation, explicit approve/reject transitions, and rollback evidence.
- `ImmutableSkillArtifactStore`: bounded content-addressed artifact staging with exclusive creation, private storage, fsync, re-hash on read, and tamper/symlink checks.
- `SkillProposalEvidenceVerifier`: bounded path-safe reads and SHA-256 evidence verification without importing or executing candidate code.
- `SkillProposalPromotionGate`: verifies that an independently approved proposal still matches the base manifest, staged artifact, and reviewed evidence immediately before operator handoff.

## Security boundary

An approved proposal is **not** an installed skill, active capability, or execution permission. The promotion gate returns `eligible_for_operator_review=true` while explicitly keeping `registered=false`, `activated=false`, and `execution_permitted=false`.

The subsystem stores digests and metadata; it does not import or execute candidate code, modify a skill manifest, register a skill, or activate it. The artifact store accepts bytes only from a trusted in-process/operator ingestion path; no public upload endpoint is included here.

## Integration still required

- Compose the ledger, artifact store, evidence verifier, and gate through the authenticated application lifecycle.
- Derive owner, author, reviewer, and operator identities from verified sessions, never request payloads or model output.
- Require a distinct authorized reviewer and a separately authorized operator for any future promotion.
- Revalidate artifact and evidence digests at the promotion boundary.
- Add durable migrations/lifecycle ownership for hosted deployments before using a shared database.
- Integrate with the existing approved-skill registry and per-invocation authorization only after independent security review.
- Add authenticated API and desktop workflows; no such UI/API is exposed by these primitives.

The proposal is a governance record, not a route to autonomous self-modification. Any future skill activation remains separately authorized, reviewed, tested, sandboxed, and auditable.

## Validation

The added focused tests cover the proposal ledger, authenticated service, HTTP API, runtime composition, and launcher wiring. Exact-head CI must pass before treating these changes as validated; these tests do not establish production readiness or safe autonomous skill modification.
