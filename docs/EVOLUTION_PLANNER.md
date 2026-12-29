# Approval-first evolution planner

`EvolutionPlanner` is the supervised proposal boundary for repository and
runtime self-improvement. It validates a bounded objective and specialist
subtasks, then persists them through `SpecialistAgentCoordinator` for
capability routing and durable idempotency.

## Example

```python
from automation.evolution_planner import EvolutionPlanner, EvolutionProposal
from automation.agent_coordinator import SubtaskSpec

planner = EvolutionPlanner(existing_coordinator)
proposal = EvolutionProposal(
    objective="Improve repository test reliability",
    request_id="reliability-upgrade-2026-12",
    subtasks=(
        SubtaskSpec(
            subtask_id="inspect-tests",
            description="Inspect test reliability and identify flaky tests",
            required_capabilities=("research",),
        ),
    ),
)
planned = planner.plan(actor_id=authenticated_actor_id, proposal=proposal)
assert planned.approval_required
assert not planned.dispatch_started
```

## Guarantees

- Objectives are non-empty, bounded text and receive a SHA-256 digest.
- Request IDs are bounded stable identifiers.
- Plans contain 1-20 validated specialist subtasks.
- Approval is forced on every evolution subtask, regardless of a weaker caller
  supplied flag.
- The idempotency key binds the request ID and objective digest, including
  maximum-length request IDs.
- Existing coordinator authorization, capability routing, dependency
  validation, and durable idempotency remain authoritative.
- Repeating the same request returns the same persisted plan.
- Reusing a request ID with a changed objective produces a distinct plan.
- Planning never calls the coordinator's dispatch/advance operation.

## Deliberate non-goals

This component does not execute agents, approve tasks, edit files, run tests,
create branches, open/merge pull requests, or deploy. Those operations remain
separate, explicitly authorized stages. The engineering test runner is not a
sandbox; untrusted code must not run in the Yuki process environment.

## Validation

`tests/test_evolution_planner.py` covers approval enforcement, no-dispatch
planning, idempotency, changed objectives, authorization failures, bounded
request IDs, and invalid input. Run with:

```bash
python -m unittest tests.test_evolution_planner tests.test_agent_coordinator
```
