import pytest

from core.context_budget import allocate_context_budget, estimate_token_count


def test_context_budget_reserves_mandatory_text_and_orders_optional_context():
    budget = allocate_context_budget(
        system_text="system",
        user_text="request",
        total_chars=20_000,
        history_chars=5_000,
        owner_memory_chars=3_000,
        working_memory_chars=2_000,
        reserve_chars=1_000,
    )
    assert budget.mandatory_chars == len("system") + len("request")
    assert budget.history_chars == 5_000
    assert budget.owner_memory_chars == 3_000
    assert budget.working_memory_chars == 2_000
    assert budget.continuity_chars == 3_000
    assert budget.reserved_chars >= 1_000
    assert budget.mandatory_chars + budget.optional_context_chars + budget.reserved_chars == budget.total_chars


def test_context_budget_drops_lower_priority_context_when_capacity_is_tight():
    budget = allocate_context_budget(
        system_text="s" * 100,
        user_text="u" * 100,
        total_chars=1_000,
        history_chars=500,
        owner_memory_chars=500,
        working_memory_chars=500,
        reserve_chars=100,
    )
    assert budget.history_chars == 500
    assert budget.owner_memory_chars == 200
    assert budget.working_memory_chars == 0
    assert budget.continuity_chars == 0
    assert budget.reserved_chars == 100



def test_explicitly_selected_task_result_outranks_working_memory_when_tight():
    budget = allocate_context_budget(
        system_text="s" * 100,
        user_text="u" * 100,
        total_chars=1_000,
        history_chars=500,
        owner_memory_chars=0,
        working_memory_chars=500,
        task_result_chars=500,
        continuity_chars=0,
        reserve_chars=100,
    )
    assert budget.task_result_chars == 200
    assert budget.working_memory_chars == 0
    assert budget.reserved_chars == 100

def test_context_budget_rejects_invalid_limits_and_mandatory_overflow():
    with pytest.raises(ValueError):
        allocate_context_budget(system_text="", user_text="", total_chars=0)
    with pytest.raises(ValueError):
        allocate_context_budget(
            system_text="s" * 100, user_text="u" * 100,
            total_chars=100, reserve_chars=1,
        )


def test_token_estimator_is_conservative_for_non_ascii_text():
    assert estimate_token_count("a" * 12) == 4
    assert estimate_token_count("你好") == 2
    with pytest.raises(TypeError):
        estimate_token_count(None)

def test_context_budget_enforces_combined_system_memory_ceiling():
    budget = allocate_context_budget(
        system_text="s" * 9_500,
        user_text="request",
        total_chars=80_000,
        history_chars=24_000,
        owner_memory_chars=6_000,
        working_memory_chars=6_000,
        reserve_chars=8_000,
        max_system_chars=10_000,
    )
    assert budget.owner_memory_chars == 500
    assert budget.working_memory_chars == 0

def test_context_budget_leaves_room_for_context_block_framing():
    system_text = "s" * 9_990
    budget = allocate_context_budget(
        system_text=system_text,
        user_text="request",
        total_chars=80_000,
        history_chars=0,
        owner_memory_chars=1_000,
        task_result_chars=1_000,
        working_memory_chars=1_000,
        continuity_chars=1_000,
        reserve_chars=0,
        max_system_chars=9_992,
    )
    composed_source_chars = (
        budget.owner_memory_chars + budget.task_result_chars
        + budget.working_memory_chars + budget.continuity_chars
    )
    assert len(system_text) + composed_source_chars <= 9_992
    assert budget.owner_memory_chars == 2
    assert budget.task_result_chars == 0


def test_context_budget_framing_reserve_covers_all_five_context_sources():
    from core.context_budget import CONTEXT_BLOCK_FRAMING_RESERVE_CHARS

    # Five application-owned labels/JSON wrappers and four inter-block separators.
    assert CONTEXT_BLOCK_FRAMING_RESERVE_CHARS == (5 * 128) + (4 * 2)


def test_context_budget_can_reserve_application_provenance_framing():
    from core.context_budget import CONTEXT_BLOCK_FRAMING_RESERVE_CHARS

    assert CONTEXT_BLOCK_FRAMING_RESERVE_CHARS == 648
    budget = allocate_context_budget(
        system_text="guidance",
        user_text="request",
        total_chars=80_000,
        history_chars=0,
        owner_memory_chars=3_000,
        task_result_chars=3_000,
        working_memory_chars=2_000,
        continuity_chars=3_000,
        reserve_chars=0,
        max_system_chars=10_000 - CONTEXT_BLOCK_FRAMING_RESERVE_CHARS,
    )
    assert (
        len("guidance") + budget.owner_memory_chars + budget.task_result_chars
        + budget.working_memory_chars + budget.continuity_chars
        + CONTEXT_BLOCK_FRAMING_RESERVE_CHARS <= 10_000
    )

    from core.context_budget import CONTEXT_BLOCK_FRAMING_RESERVE_CHARS

    assert CONTEXT_BLOCK_FRAMING_RESERVE_CHARS == 648
    budget = allocate_context_budget(
        system_text="guidance",
        user_text="request",
        total_chars=80_000,
        history_chars=0,
        owner_memory_chars=3_000,
        task_result_chars=3_000,
        working_memory_chars=2_000,
        continuity_chars=3_000,
        reserve_chars=0,
        max_system_chars=10_000 - CONTEXT_BLOCK_FRAMING_RESERVE_CHARS,
    )
    assert (
        len("guidance") + budget.owner_memory_chars + budget.task_result_chars
        + budget.working_memory_chars + budget.continuity_chars
        + CONTEXT_BLOCK_FRAMING_RESERVE_CHARS <= 10_000
    )
