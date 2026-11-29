import math

import pytest

from core.sandbox_executor import SandboxExecutionProfile, SandboxExecutionResult
from core.sandbox_policy import SandboxPolicy


def profile(**overrides):
    values = {
        "spec_id": "spec-1",
        "image": "python@sha256:" + "a" * 64,
        "policy": SandboxPolicy().validate(),
        "command": ("python", "-V"),
        "workspace_resolver": lambda _task: "/workspace",
    }
    values.update(overrides)
    return SandboxExecutionProfile(**values)


def test_profile_accepts_immutable_digest_and_validated_policy():
    item = profile()
    assert item.image.endswith("a" * 64)
    assert item.command == ("python", "-V")


@pytest.mark.parametrize("image", [
    "python:latest",
    "python@sha256:" + "A" * 64,
    "python@sha256:" + "a" * 63,
    "python@sha256:" + "a" * 64 + " extra",
    "",
])
def test_profile_rejects_mutable_or_malformed_image_reference(image):
    with pytest.raises(ValueError, match="immutable sha256"):
        profile(image=image)


@pytest.mark.parametrize("command", [
    (),
    ["python"],
    ("python", ""),
    ("python", "bad\x00arg"),
    ("python", "x" * 4097),
])
def test_profile_rejects_mutable_or_malformed_command(command):
    with pytest.raises(ValueError):
        profile(command=command)


def test_profile_requires_callable_workspace_resolver():
    with pytest.raises(TypeError, match="workspace_resolver"):
        profile(workspace_resolver="/workspace")


def test_result_accepts_bounded_success():
    result = SandboxExecutionResult(
        exit_code=0, stdout=b"ok", stderr=b"", duration_seconds=0.25,
        container_id="b" * 64,
    )
    assert result.exit_code == 0
    assert result.stdout == b"ok"


@pytest.mark.parametrize("duration", [-1, True, float("nan"), float("inf"), -float("inf")])
def test_result_rejects_invalid_or_non_finite_duration(duration):
    with pytest.raises(ValueError, match="duration_seconds"):
        SandboxExecutionResult(
            exit_code=0, stdout=b"", stderr=b"", duration_seconds=duration,
        )


def test_result_rejects_bool_exit_code_and_non_bytes_output():
    with pytest.raises(ValueError, match="exit_code"):
        SandboxExecutionResult(
            exit_code=True, stdout=b"", stderr=b"", duration_seconds=0,
        )
    with pytest.raises(TypeError, match="stdout and stderr"):
        SandboxExecutionResult(
            exit_code=0, stdout="text", stderr=b"", duration_seconds=0,
        )


def test_result_rejects_malformed_container_identity():
    with pytest.raises(ValueError, match="container ID"):
        SandboxExecutionResult(
            exit_code=0, stdout=b"", stderr=b"", duration_seconds=0,
            container_id="short",
        )


def test_result_rejects_combined_output_over_absolute_limit():
    with pytest.raises(ValueError, match="absolute result bound"):
        SandboxExecutionResult(
            exit_code=0, stdout=b"x" * 8_388_609,
            stderr=b"x" * 8_388_608, duration_seconds=0,
        )
