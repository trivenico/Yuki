from __future__ import annotations

import pytest

from core.sandbox_executor import SandboxExecutionProfile, SandboxExecutionResult
from core.sandbox_policy import SandboxPolicy


def _profile(**overrides):
    values = {
        "spec_id": "spec-1",
        "image": "python@sha256:" + "a" * 64,
        "policy": SandboxPolicy().validate(),
        "command": ("python", "-V"),
        "workspace_resolver": lambda task: "/workspace",
    }
    values.update(overrides)
    return SandboxExecutionProfile(**values)


def test_profile_accepts_digest_pinned_immutable_request():
    profile = _profile()
    assert profile.command == ("python", "-V")
    assert profile.workspace_resolver(object()) == "/workspace"


@pytest.mark.parametrize("image", ["python:latest", "python@sha256:short", "python@sha256:" + "A" * 64])
def test_profile_rejects_mutable_or_malformed_image(image):
    with pytest.raises(ValueError, match="sha256"):
        _profile(image=image)


def test_profile_rejects_mutable_command_and_bad_policy():
    with pytest.raises(ValueError, match="immutable tuple"):
        _profile(command=["python", "-V"])
    with pytest.raises(TypeError, match="SandboxPolicy"):
        _profile(policy=object())


def test_result_accepts_bounded_terminal_result():
    result = SandboxExecutionResult(
        exit_code=0, stdout=b"ok", stderr=b"",
        duration_seconds=0.25, container_id="c" * 64,
    )
    assert result.exit_code == 0
    assert result.container_id == "c" * 64


@pytest.mark.parametrize("exit_code", [True, -2, 256])
def test_result_rejects_invalid_exit_code(exit_code):
    with pytest.raises(ValueError, match="exit_code"):
        SandboxExecutionResult(exit_code=exit_code, stdout=b"", stderr=b"", duration_seconds=0)


def test_result_rejects_invalid_output_and_duration():
    with pytest.raises(TypeError, match="bytes"):
        SandboxExecutionResult(exit_code=0, stdout="oops", stderr=b"", duration_seconds=0)
    with pytest.raises(ValueError, match="duration"):
        SandboxExecutionResult(exit_code=0, stdout=b"", stderr=b"", duration_seconds=float("nan"))
    with pytest.raises(ValueError, match="container_id"):
        SandboxExecutionResult(exit_code=0, stdout=b"", stderr=b"", duration_seconds=0, container_id="short")
