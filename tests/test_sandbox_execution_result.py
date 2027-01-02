from __future__ import annotations

import math

import pytest

from core.sandbox_executor import SandboxExecutionResult


def _result(duration: float) -> SandboxExecutionResult:
    return SandboxExecutionResult(
        exit_code=0,
        stdout=b"",
        stderr=b"",
        duration_seconds=duration,
        timed_out=False,
        output_truncated=False,
        container_id="a" * 64,
    )


@pytest.mark.parametrize("duration", [math.nan, math.inf, -math.inf])
def test_execution_result_rejects_non_finite_duration(duration):
    with pytest.raises(ValueError, match="finite"):
        _result(duration)


@pytest.mark.parametrize("duration", [0, 0.125, 30, 3600.5])
def test_execution_result_accepts_finite_non_negative_duration(duration):
    assert _result(duration).duration_seconds == duration


def test_execution_result_rejects_boolean_duration():
    with pytest.raises(ValueError, match="finite"):
        _result(True)
