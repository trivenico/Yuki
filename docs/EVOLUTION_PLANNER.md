# Approval-first evolution planner

`EvolutionPlanner` is a bounded planning boundary for supervised Yuki
self-improvement. It accepts a structured proposal, forces approval on every
subtask, and delegates capability routing and durable idempotency to the
existing `SpecialistAgentCoordinator`.

## Example

```python
from automation.evolution_planner import EvolutionPlanner, EvolutionProposal
from automation.agent_coordinator import SubtaskSpec

planner = EvolutionPlanner(existing_coordinator)
proposal = EvolutionProposal(
    objective="Improve repository test reliability",
    request_id="reliability-upgrade-2027-01",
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

- Objective text is bounded, UTF-8 encodable, and represented by a SHA-256
  digest in the returned proposal result.
- Request IDs are bounded so the derived idempotency key stays within the
  coordinator's 200-character contract.
- Plans contain 1-20 validated specialist subtasks.
- Approval is forced on every evolution subtask, regardless of a weaker
  caller-supplied flag.
- Existing coordinator authorization, capability routing, dependency
  validation, and durable idempotency remain authoritative.
- Repeating the same request returns the same persisted plan.
- Reusing a request ID with a changed objective produces a distinct plan.
- Planning does not call the coordinator's dispatch/advance operation.

## Deliberate non-goals

This component does not execute agents, approve tasks, edit files, run tests,
create branches, open pull requests, merge, or deploy. Those operations must
remain separate, explicitly authorized stages. The existing engineering test
runner is not a sandbox; untrusted code must not be run in the Yuki process
environment. An evolution proposal is not permission to execute it.

## Validation

`tests/test_evolution_planner.py` covers approval enforcement, no-dispatch
planning, idempotency, changed objectives, authorization failures, invalid
UTF-8, and the coordinator's idempotency-key length boundary. Run with:

```bash
python -m unittest tests.test_evolution_planner tests.test_agent_coordinator
```


## CLI entry point

The lightweight `main.py` dispatcher routes the following command to this
proposal-only workflow:

```bash
python main.py brain evolve "Improve test reliability" --request-id reliability-1
```

The command uses the authenticated host-owned local operator identity, persists
one research review subtask with approval forced on, and returns the plan ID and
objective digest. It does not call `advance`, start a worker, modify source
files, or run tests. A missing request ID is replaced with a fresh random ID;
pass the same explicit ID to retry an identical proposal.
