# Owner-scoped learning service

## Recovered implementation

The canonical `main` branch now includes the owner-scoped learning service
selectively recovered from the legacy preference-learning work:

- `LearningConsentStore`: consent defaults off; local learning and model
  training eligibility are separate booleans. Enabling either requires an
  explicit confirmation value; training eligibility cannot be enabled without
  local-learning consent.
- `ExperienceStore`: bounded, content-minimizing task outcome and feedback
  records, with source-event idempotency, schema migration, aggregate-only
  summaries and deletion.
- `PreferenceStore`: bounded pairwise strategy comparisons, aggregate
  recommendations and deletion.
- `OwnerLearningService`: hashes owner identifiers into separate private
  namespaces, serializes writes with consent revocation, revokes consent before
  attempting erasure, and exposes advisory strategy/insight results.
- `insight_engine`: deterministic aggregate analysis that cannot execute
  actions, alter permissions or modify model weights.
- `ImprovementProposalStore`: owner-namespaced, bounded and idempotent
  proposals derived from aggregate-only insights. Proposals can be listed or
  dismissed by the owner; they are advisory records, not executable plans.
  Proposal data is erased with the owner's learning records when local-learning
  consent is revoked or the owner is deleted.

The consent, experience and improvement-proposal ledgers read through a
verified file descriptor, use POSIX no-follow opens where supported, validate
the opened file, enforce single-link regular files and bound the bytes read.
Windows reparse-point and ACL hardening remains a separate acceptance
requirement.

## Explicit limitations

The service is composed into the loopback authenticated API through
`api.launcher`, `api.runtime` and `AuthenticatedLearningAPI`. The learning
API derives the owner from the authenticated session; it never accepts an
owner ID in the request body. The following proposal endpoints are available:

- `GET /v1/learning/proposals`: list the authenticated owner's pending proposals.
- `POST /v1/learning/proposals/generate`: generate proposals from aggregate
  signals. Requires local-learning consent; accepts only bounded
  `min_samples` and `failure_threshold` options.
- `POST /v1/learning/proposals/{proposal_id}/dismiss`: dismiss an owner's
  proposal with an explicit `{"confirm": true}` body.

Proposal generation and review are reachable through the authenticated web/API
composition and the local operator CLI:

- `yuki learning proposals list`
- `yuki learning proposals generate`
- `yuki learning proposals dismiss {proposal_id}`

The CLI is a local single-owner surface and uses the local operator identity;
dismissal requires an interactive confirmation. These commands do not initialize
a model provider. The service itself does not authenticate arbitrary owner
arguments; callers outside the authenticated API must derive owner identity
from a trusted principal.

`TaskRuntime` now has an optional post-commit hook for success/failure signals.
It requires both an `OwnerLearningService`-compatible object and a trusted
`learning_owner_resolver(WorkflowRun)` callback. The resolver must derive the
owner from immutable authenticated task metadata, not from the completing
worker or request data. The hook is disabled unless both dependencies are
provided, is best-effort after the durable task transition, and uses a stable
source-event key for idempotency. Regression tests cover distinct worker/owner
identities and learning-store failure isolation.

The opt-in local worker factory in `automation.local_worker_runtime` composes
the task hook with its trusted host-supplied owner identity and constructs a
bounded `LearningReconciliationWorker`. A host can explicitly invoke a
bounded reconciliation pass; this worker does not start itself or enumerate
accounts. The local CLI also exposes a one-shot `learning reconcile` command.
The standard hosted specialist launcher intentionally keeps task execution
deny-all and does not configure a hosted task-owner resolver or background
learning scheduler. The authenticated API exposes explicit feedback, consent,
insights, recommendations and proposal review. No prompt, response, conversation
transcript, artifact or credential is collected by these ledgers.

The `model_training` flag records eligibility only. No dataset export,
fine-tuning, reward-model training, online weight updates or model promotion is
implemented. Everyday improvement should first use owner-controlled retrieval,
aggregate strategy evidence and explicit feedback. Any future training pipeline
requires independent review, provenance, deletion propagation, offline
evaluation and human promotion approval.

## Required production acceptance

1. Authenticate and authorize the owner at every API/runtime boundary.
2. Compose the optional task hook only with a trusted resolver that recovers the owner from persisted authenticated task metadata; call it only after durable task state transitions commit.
3. Ensure learning-store failure cannot change task success/failure semantics.
4. Verify revocation/deletion races, retries, owner isolation and account
   deletion propagation, including backup retention.
5. Add Windows/Linux CI for file permissions, reparse points, locks and
   concurrent access.
6. Integrate retention policy, operator-visible health and recovery.
7. Keep learning disabled by default and cloud/training execution separately
   gated.

Until these are complete, do not expose the service directly to the network or
claim end-to-end learning lifecycle support.
