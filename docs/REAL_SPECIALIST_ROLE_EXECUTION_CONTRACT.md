# Real specialist role execution contract

## Non-negotiable product rule

A role label, persona, system prompt, or model-generated answer is not proof that
Yuki can perform that job. A specialist is operational only when its tools are
actually connected, permissions are enforced, work is executed in a bounded
runtime, and the result includes independently inspectable evidence.

Yuki must report the difference between:
- **Text-only:** can reason about supplied text and draft recommendations; cannot
  claim it inspected a repository, ran tests, published content, or created assets.
- **Not integrated:** the product contract is defined, but the tools/runtime are
  not yet connected.
- **Tool-enabled:** all required capabilities are connected and tested. This
  state must never be set merely because a model returned a plausible answer.

## Current truth in the codebase

The initial specialist cohort uses provider-backed text handlers. The current
coding handler is advisory and explicitly does not edit files or run code.
Research, testing, and security handlers similarly operate on supplied material.
They are useful assistants, but they are not yet autonomous professional roles.

The automation/role_execution_contracts.py module is the source of truth for
required capabilities and evidence. The readiness evaluator fails closed: even
if all capability names are supplied, a role cannot be marked ready until its
implementation state is explicitly changed to tool_enabled after real
integration and verification.

## Software Engineer: required production workflow

1. Read the repository, branch, project instructions, dependency graph, and
   relevant tests before proposing edits.
2. Create or use an isolated working branch and make real file changes.
3. Run targeted tests, then the relevant full test/lint/type/security checks.
4. Inspect the diff for scope, secrets, generated files, dependency changes,
   compatibility, and regressions.
5. Commit with exact changed-file and commit evidence.
6. Report test run IDs and actual results. If execution is unavailable, say so.
7. Keep changes unmerged and undeployed until the owner authorizes those actions.

A coding model without repository read/write and test execution is not a
Software Engineer; it is a coding advisor.

## Content Creator: required production workflow

1. Establish audience, format, platform constraints, and factual claims.
2. Research claims and preserve source references where factual accuracy matters.
3. Create original copy and requested media/assets using connected creation tools.
4. Check factual accuracy, originality, third-party rights, and asset licenses.
5. Produce platform-ready exports and a manifest describing sources and assets.
6. Report whether content is a draft, approved, scheduled, or actually published.

A model that only writes paragraphs is a copywriting assistant, not a complete
content-creation operation. Publishing requires explicit owner approval and a
connected platform integration.

## Common rules for every specialist

- Least-privilege tools scoped to the assigned task and owner.
- No tool access inferred from prompts or model output.
- Structured inputs/outputs and explicit acceptance criteria.
- Evidence attached to every claimed external action.
- Human approval for publication, deployment, purchases, destructive changes,
  credential access, and other consequential actions.
- Independent verification where practical; never let an agent approve its own
  high-impact output.
- Clear unavailable/blocked/degraded states rather than fabricated success.

## Delivery sequence

1. Implement repository-backed software-engineering tools and an isolated
   execution workspace, starting with read-only inspection and patch preview.
2. Add owner-approved branch writes and sandboxed test execution with resource
   limits, network restrictions, and audit records.
3. Upgrade code review and QA from prompt-only roles to evidence-driven roles.
4. Add content research, original asset generation, rights checking, and export
   integrations; add publishing only behind explicit owner approval.
5. Integrate role readiness into coordinator routing so tasks cannot be routed
   to a role whose actual tools are absent.

The first cohort remains text-only until these gates are completed. This is
intentional and prevents Yuki from claiming capabilities it does not possess.
