# Skill improvement proposal governance

## Purpose

Yuki may learn which strategies work and may prepare a proposed skill revision,
but it must not silently edit, install, register, or execute modified skill code.
The proposal ledger is a metadata-only governance boundary between observed
improvement opportunities and the existing trusted skill approval workflow.

## Proposal contract

Each proposal records:

- owner and author identities;
- skill name and positive, owner/skill-unique version;
- exact base manifest SHA-256 and proposed artifact SHA-256;
- a bounded rationale category;
- one to twenty evidence records containing only an evidence kind and SHA-256;
- lifecycle state and independent reviewer identity;
- a digest of the review evidence.

Raw source code, prompts, task results, conversation content, secrets, and
arbitrary evidence URLs are not stored. The proposed artifact must be held and
evaluated by a separate trusted pipeline; a digest in this ledger is not proof
that tests ran or that the artifact is safe.

## Read-only evidence verification

`SkillProposalEvidenceVerifier` hashes a proposed artifact and bounded evidence
files beneath an operator-configured evidence root. It rejects absolute or
traversal paths, symlink components, non-regular files, and files over the
configured size limits. It returns SHA-256 metadata only; it never parses or
executes candidate code.

This helper is not a sandbox or a complete defense against concurrent hostile
filesystem mutation. Production deployments must use an isolated, immutable
artifact/evidence staging area with restrictive OS permissions. It does not
attest that a test report is truthful or that a test was actually executed.

## Lifecycle and authorization

The proposal lifecycle is `pending_review` to `approved` or `rejected`; an
approved proposal may later be marked `rolled_back` only through a separately
verified operator workflow.

- The author cannot review their own proposal.
- Reviews bind to the exact proposed artifact digest.
- Audit events are append-only and protected by SQLite triggers.
- Reads and mutations are owner-scoped.
- Versions are unique per owner and skill.
- Every mutation uses a SQLite transaction and private database path.
- `AuthorizedSkillProposalService` resolves a live `BuiltInAuthService` session
  for each operation and derives owner, author, and reviewer identities from
  that session; caller-supplied identities are not trusted.
- Review and operator preflight require the authenticated `workflow:approve`
  permission. The raw SQLite ledger is an internal primitive, not an API.

## Authenticated HTTP surface

The canonical API runtime composes `AuthenticatedSkillProposalAPI` around the
conversation application. The launcher stores the proposal ledger in Yuki's
private profile workspace and injects the session-authorized service.

Routes:

- `POST /v1/skill-proposals` — submit metadata-only proposal; owner and author
  are derived from the live session.
- `GET /v1/skill-proposals` — list the caller's proposals (bounded limit).
- `GET /v1/skill-proposals/{proposal_id}` — read an own proposal.
- `GET /v1/skill-proposals/{proposal_id}/events` — read own audit events.
- `POST /v1/skill-proposals/owners/{owner_id}/{proposal_id}/review` — requires
  `workflow:approve`; reviewer identity is session-derived.
- Rollback through the public HTTP API remains unavailable until it can revoke
  the exact approved manifest digest from the trusted registry and verify that
  no active instance remains wired.

Requests use bounded JSON bodies, reject duplicate keys and non-finite JSON
constants, and return no-store/nosniff responses. The API exposes proposal
metadata only; it does not accept source code, artifact paths, or execute
candidate code. Operator preflight is a trusted service operation, not a
public endpoint. The local web launcher is loopback-only; public exposure needs
separate central-security, reverse-proxy, trusted-host, and deployment review.

## Immutable artifacts and digest-bound preflight

`ImmutableSkillArtifactStore` is the trusted in-process ingestion boundary for
candidate bytes. It accepts bounded byte strings from an operator-controlled
caller, computes SHA-256, and writes to a private content-addressed directory
using exclusive creation. Repeated ingestion of identical bytes is idempotent;
existing content is re-read and re-hashed rather than overwritten. Reads reject
invalid identifiers, symlinks, non-regular files, oversized content, and
digest mismatches. The artifact identifier is the SHA-256 digest.

`SkillProposalPromotionGate` is a read-only preflight. Immediately before an
operator handoff it:

1. Loads the proposal under the authenticated owner's namespace.
2. Requires `approved` state and a reviewer distinct from the author.
3. Requires the current base-manifest digest to match the reviewed base digest.
4. Re-reads the staged artifact and evidence files and recomputes their digests.
5. Returns a deterministic verification digest and
   `eligible_for_operator_review=true`, while keeping `registered=false`,
   `activated=false`, and `execution_permitted=false`.

Production composition supplies the immutable artifact store and an
operator-controlled evidence root. The gate is not an installer, registry
adapter, sandbox, or authorization system. The caller must authenticate the
owner and operator and enforce reviewer roles. The next trusted promotion
service must separately validate the manifest, permissions, isolation results,
and persistent skill approval before registration; invocation remains subject
to fresh per-invocation approval.

## Rollback boundary

Changing a proposal row to `rolled_back` is not deployment rollback and does
not revoke a registered skill or stop an already-running instance. A future
rollback implementation must bind the approved artifact digest to the
persistent `SkillApprovalStore`, revoke that exact approval, verify the
registry no longer wires it, and record auditable evidence before reporting
success. Until that composition exists, public rollback is deliberately
unavailable.

## Validation and limitations

The focused governance workflow exercises ledger, artifact, evidence,
promotion-gate, authenticated-service, and API tests on its configured CI
matrix. A passing workflow would validate those contracts only; it would not
establish that a proposed skill is safe, activated, or production-ready.

The artifact and evidence roots must be writable only by the trusted Yuki
service/operator account. Evidence ingestion remains restricted to trusted
operators. This design does not provide an OS sandbox, independent test
attestation, registry promotion, or automatic rollback.
