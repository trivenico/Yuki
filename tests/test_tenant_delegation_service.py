from __future__ import annotations

import pytest

from automation.tenant_delegation_service import (
    build_configured_supervisor,
    load_supervisor_factory,
)


def test_factory_spec_rejects_expression_and_task_payload_syntax():
    for value in ("os:system;rm -rf /", "__import__('os')", "module.attr", "", "x:" + "a" * 250):
        with pytest.raises(ValueError):
            load_supervisor_factory(value)


def test_factory_must_be_callable():
    with pytest.raises(TypeError):
        build_configured_supervisor(None)


def test_factory_must_return_exact_supervisor_type():
    with pytest.raises(TypeError):
        build_configured_supervisor(lambda: object())
