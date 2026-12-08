import pytest

from automation.agent_execution_spec import AgentExecutionSpec, ExecutionBudget


def _spec(**overrides):
    values = {
        "spec_id": "spec-1",
        "role": "reviewer",
        "instructions": "Run the approved task",
        "capabilities": ("sandbox.execute",),
        "budget": ExecutionBudget(max_runtime_seconds=30, max_memory_mb=128),
    }
    values.update(overrides)
    return AgentExecutionSpec(**values)


def test_execution_spec_is_immutable_and_accepts_valid_contract():
    spec = _spec()
    assert spec.spec_id == "spec-1"
    assert spec.capabilities == ("sandbox.execute",)
    with pytest.raises(AttributeError):
        spec.role = "admin"


@pytest.mark.parametrize("value", [True, 0, -1, 3601, 1.5, "30"])
def test_runtime_budget_rejects_invalid_values(value):
    with pytest.raises((TypeError, ValueError)):
        ExecutionBudget(max_runtime_seconds=value)


@pytest.mark.parametrize("value", [True, 63, 65_537, 1.5, "128"])
def test_memory_budget_rejects_invalid_values(value):
    with pytest.raises((TypeError, ValueError)):
        ExecutionBudget(max_memory_mb=value)


@pytest.mark.parametrize("field,value", [
    ("spec_id", ""),
    ("spec_id", "../escape"),
    ("role", ""),
    ("role", "role with spaces"),
    ("instructions", "  "),
    ("instructions", "x" * 20_001),
    ("capabilities", []),
    ("capabilities", ()),
    ("capabilities", ("sandbox.execute", "sandbox.execute")),
    ("capabilities", ("Sandbox.execute",)),
    ("capabilities", ("sandbox.execute;admin",)),
    ("budget", object()),
])
def test_execution_spec_rejects_malformed_contract(field, value):
    with pytest.raises((TypeError, ValueError)):
        _spec(**{field: value})


def test_execution_spec_rejects_more_than_64_capabilities():
    capabilities = tuple(f"tool.capability{i}" for i in range(65))
    with pytest.raises(ValueError, match="64"):
        _spec(capabilities=capabilities)
