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

`SkillProposalEvidenceVerifier` can hash a proposed artifact and bounded
evidence files beneath an operator-configured evidence root. It rejects
absolute/traversal paths, symlink components, non-regular files, and files over
the configured size limits. It returns SHA-256 metadata only; it never parses
or executes candidate code. The caller must submit the returned digests to the
proposal ledger and retain the evidence under an access-controlled location.

This helper is not a sandbox or a complete defense against concurrent hostile
filesystem mutation. Production deployments must use an isolated, immutable
artifact/evidence staging area with restrictive OS permissions. It does not
attest that a test report is truthful or that a test was actually executed.

## Lifecycle

`pending_review` -> `approved` or `rejected`; an approved proposal may later
be marked `rolled_back` with a rollback evidence digest.

- The author cannot review their own proposal.
- Reviews bind to the exact proposed artifact digest.
- Audit events are append-only and protected by SQLite triggers.
- All reads and mutations are owner-scoped.
- Versions are unique per owner and skill.
- Every mutation uses a SQLite transaction and private database path.

## Authenticated HTTP surface

The canonical API runtime can compose `AuthenticatedSkillProposalAPI` around
the conversation application. The launcher persists the proposal ledger at
`skill-proposals.sqlite3` in Yuki's private workspace and injects the
session-authenticated service.

Routes:

- `POST /v1/skill-proposals` — submit metadata-only proposal; author/owner are
  derived from the live session.
- `GET /v1/skill-proposals` — list the caller's proposals (bounded limit).
- `GET /v1/skill-proposals/{proposal_id}` — read an own proposal.
- `GET /v1/skill-proposals/{proposal_id}/events` — read own audit events.
- `POST /v1/skill-proposals/owners/{owner_id}/{proposal_id}/review` — requires
  `workflow:approve`; reviewer identity is session-derived.
- The rollback route currently returns `409 trusted_registry_rollback_not_configured`.
  Proposal-ledger state changes are not deployment rollback and must not imply
  that an active skill has been disabled.

Requests use bounded JSON bodies, reject duplicate keys and non-finite JSON
constants, and return no-store/nosniff responses. The API exposes proposal
metadata only; it does not accept source code, artifact paths, or execute
candidate code. The operator preflight remains a trusted service operation,
not a public endpoint. Production central-security and deployment review are
still required before public exposure.

Rollback is deliberately unavailable over HTTP: changing a proposal row to
`rolled_back` does not revoke a registered skill or stop an already-running
instance. A future rollback implementation must bind the approved artifact
digest to the persistent `SkillApprovalStore`, revoke that exact approval,
verify the registry no longer wires it, and record auditable evidence before
reporting success.


## Session-authenticated proposal operations

`AuthorizedSkillProposalService` is the trusted service facade over the raw
metadata ledger. It resolves a live session through `BuiltInAuthService` for
each operation and derives submission owner/author identities from that
session. Caller-supplied owner or author identity fields are rejected.

- Owners can list, read and inspect events only in their own namespace.
- Review and operator preflight require the authenticated
  `workflow:approve` permission (admin/operator roles in the current auth
  policy). The HTTP rollback route is deliberately disabled until it can revoke
  the exact manifest digest from the trusted registry.
- Reviewer actor IDs are taken from the resolved session, never from request
  payloads.
- Independent reviewer separation is enforced both by the facade and ledger.
- A revoked, expired, disabled-user or malformed session is rejected.

The raw SQLite ledger remains an internal primitive, not an API. Any future
HTTP/CLI adapter must resolve the bearer/session credential first and call
this facade; it must never expose raw store mutation methods. The facade does
not itself create an HTTP endpoint or change the skill registry.

## Digest-bound promotion preflight

`SkillProposalPromotionGate` is a read-only preflight for an independently
approved proposal. Immediately before an operator handoff it:

1. Loads the proposal under the authenticated owner's namespace.
2. Requires the proposal state to be `approved` and reviewer identity to be
   present and distinct from the author.
3. Requires the current base-manifest digest to match the proposal's reviewed
   base digest.
4. Re-reads the staged artifact and every evidence file and recomputes their
   digests; any changed or missing byte blocks the handoff.
5. Returns a deterministic verification digest and explicit
   `eligible_for_operator_review=true`, while keeping
   `registered=false`, `activated=false`, and
   `execution_permitted=false`.

The gate is not an installer, registry adapter, sandbox, or authorization
system. Its caller must authenticate the owner and operator and enforce
reviewer roles. The next trusted promotion service must separately validate
the skill manifest, permissions, isolation results and existing persistent
approval store before registration; invocation remains subject to fresh
per-invocation approval.

## Important security boundary

An approved proposal is **not** an installed skill and is **not** an execution
permission. This module does not import candidate code, modify a skill
manifest, register a skill, or change the active registry. The existing
`SkillApprovalStore` and `ApprovedSkillRuntime` remain separate controls:
a future promotion service must re-read the artifact, verify the exact digest,
run isolated tests and security checks, require an authorized operator to
approve the manifest, and preserve rollback evidence before any registration.

The ledger records actor identities but does not authenticate them. Production
API/CLI composition must supply authenticated owner identity and enforce
reviewer/operator roles before calling mutation methods. It must not expose
these methods directly to an untrusted model planner.


## Immutable content-addressed artifact staging

`ImmutableSkillArtifactStore` is the trusted in-process ingestion boundary for
candidate bytes. It accepts bounded byte strings from an operator-controlled
caller, computes SHA-256, and writes to a private content-addressed directory
using exclusive creation. Repeated ingestion of identical bytes is idempotent;
existing content is re-read and re-hashed rather than overwritten. Reads reject
invalid identifiers, symlinks, non-regular files, oversized content, and
digest mismatches. The artifact identifier is the SHA-256 digest.

The promotion preflight now requires an `artifact_id` from this store by
default and verifies it against the proposal's reviewed digest. Mutable
relative-path verification is available only when a caller explicitly opts
into the development/test compatibility mode. Production callers must retain
the default `require_immutable_artifacts=true` setting.

The store does not accept HTTP uploads, execute or parse candidate code,
validate manifests, or provide an OS sandbox. Its root must be writable only
by the trusted Yuki service/operator account. Evidence reports still use the
separate bounded verifier and require an immutable evidence-store follow-up.

## Validation

The proposal safety workflow runs the focused tests on Linux and Windows with
Python 3.11 and 3.12. Passing that workflow validates the ledger tests only;
it does not establish that a proposed skill is safe, activated, or production
ready.


## Canonical runtime composition

The local API launcher now creates the immutable artifact store and a separate
private evidence root under the configured Yuki workspace, then injects both
through the promotion gate into the session-authorized proposal service. The
operator preflight service accepts an immutable `artifact_id`; it no longer
accepts a mutable candidate path. Evidence is still selected from the
operator-controlled evidence root and re-hashed at preflight time.

This composition enables digest-bound preflight only. It does not expose
artifact ingestion or operator preflight through the public proposal HTTP API,
and it does not register, import, execute, activate, or revoke candidate code.
The deployment must protect the workspace with OS-level access controls and
must keep evidence ingestion restricted to trusted operators.
