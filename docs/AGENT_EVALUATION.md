# Independent specialist evaluation

`automation.agent_evaluation.AgentEvaluationEngine` records bounded, independent
reviews and computes a deterministic quorum outcome. It is a review ledger, not
a semantic judge and not proof that reviewers are independent models.

## Host integration contract

- The host supplies a trusted authorization callback. Actor identity must come
  from the authenticated application principal, never from prompt text or a
  caller-selected role.
- Register reviewer IDs from an owner-controlled allowlist. Removing a reviewer
  from that allowlist immediately excludes that reviewer's historical vote from
  newly computed consensus.
- Use a lowercase 64-character SHA-256 digest of an immutable commit, artifact,
  or evaluation-run evidence snapshot as `subject_id`. The engine validates this
  format. Do not use a mutable branch name or free-form task description as the
  subject.
- Reviewers must inspect the same immutable evidence snapshot. The host must
  ensure reviewer processes do not share an untrusted context if independence is
  a requirement.
- A result of `approved` is an advisory quorum result. It does not merge code,
  deploy software, grant permissions, or replace required human approvals.

## Consensus policy

- A reject vote vetoes approval.
- Fewer than the configured independent reviews yields `awaiting_reviews`.
- Any revise vote yields `revision_required`.
- Approval requires the configured number of approve votes and every submitted
  rubric score to meet the configured minimum.
- Conflicting or insufficient evidence is not converted into approval.
- Scores are averaged per rubric dimension for transparent reporting.

Reviews are bounded to at most 256 per subject by default (configurable to a
smaller limit), persisted in private SQLite storage, idempotent, and unique per
reviewer/subject. Submission checks the cap inside the same immediate SQLite
transaction, and consensus reads at most the configured limit plus one row to
detect legacy over-limit data without unbounded materialization. Authorization callback exceptions fail closed. Review
records are not automatically shared across owners; the host authorization
callback must enforce subject-level access.

## Limitations

The engine does not call models, infer reviewer competence, inspect source code,
run tests, verify artifacts, or prove that a reviewer read the evidence. It
records reviewer assertions and computes deterministic policy outcomes. It must
be connected to a trusted review orchestrator that binds each review to
cryptographically identified evidence before it can be used in release policy.

This capability supports measurable engineering quality and safer multi-agent
coordination. It is not evidence of AGI or ASI.
