import pytest

from automation.agent_execution_spec import AgentExecutionSpec, ExecutionBudget


def test_execution_spec_is_immutable_and_accepts_valid_declaration():
    spec = AgentExecutionSpec(
        spec_id="spec-1",
        role="reviewer",
        instructions="Review the approved task",
        capabilities=("sandbox.execute",),
        budget=ExecutionBudget(max_runtime_seconds=30, max_memory_mb=128),
    )
    assert spec.spec_id == "spec-1"
    with pytest.raises((AttributeError, TypeError)):
        spec.role = "operator"


@pytest.mark.parametrize("runtime,memory", [(0, 128), (86401, 128), (30, 15), (30, 1_048_577), (True, 128)])
def test_execution_budget_rejects_invalid_limits(runtime, memory):
    with pytest.raises(ValueError):
        ExecutionBudget(max_runtime_seconds=runtime, max_memory_mb=memory)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"spec_id": "../escape"},
        {"role": ""},
        {"instructions": " "},
        {"capabilities": ("sandbox.execute", "sandbox.execute")},
        {"capabilities": ("Sandbox.Execute",)},
        {"budget": object()},
    ],
)
def test_execution_spec_rejects_invalid_declarations(kwargs):
    values = {
        "spec_id": "spec-1",
        "role": "reviewer",
        "instructions": "Review the task",
        "capabilities": ("sandbox.execute",),
        "budget": ExecutionBudget(max_runtime_seconds=30, max_memory_mb=128),
    }
    values.update(kwargs)
    with pytest.raises((TypeError, ValueError)):
        AgentExecutionSpec(**values)
