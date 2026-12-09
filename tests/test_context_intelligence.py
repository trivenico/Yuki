import pytest

from core.context_intelligence import select_context_entries


def test_context_selection_deduplicates_case_and_whitespace_variants():
    selected = select_context_entries(
        [
            {"text": "  Preferred   answer style "},
            {"text": "preferred answer style"},
            {"text": "A separate fact"},
        ],
        "answer style",
    )
    assert [item["text"] for item in selected] == [
        "Preferred   answer style",
        "A separate fact",
    ]


def test_context_selection_prioritizes_query_relevance_and_keeps_stable_ties():
    selected = select_context_entries(
        [
            {"text": "A general note"},
            {"text": "The deployment region is London"},
            {"text": "Deployment uses a staged rollout"},
        ],
        "deployment rollout",
    )
    assert [item["text"] for item in selected] == [
        "Deployment uses a staged rollout",
        "The deployment region is London",
        "A general note",
    ]


def test_context_selection_never_truncates_records_to_fit_budget():
    entries = [
        {"text": "high relevance deployment " + "x" * 500},
        {"text": "small deployment note"},
    ]
    selected = select_context_entries(
        entries, "deployment", max_chars=300,
    )
    assert selected == [{"text": "small deployment note"}]


def test_context_selection_validates_input_and_limits():
    with pytest.raises(ValueError):
        select_context_entries([{"text": ""}], "query")
    with pytest.raises(ValueError):
        select_context_entries([], "query", max_entries=0)
    with pytest.raises(TypeError):
        select_context_entries(None, "query")
