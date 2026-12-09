import hashlib

import pytest

from core.context_continuity import build_continuity_context


def test_continuity_excerpts_preserve_exact_text_and_source_digest():
    content = "We decided the API must preserve owner isolation.\nThe weather was pleasant."
    result = build_continuity_context(
        [{"role": "user", "content": content, "sequence": 17}],
        max_chars=1_000,
    )
    assert result is not None
    assert "We decided the API must preserve owner isolation." in result
    assert "source:17" in result
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
    assert len(digest) == 64
    assert f"sha256:{digest}" in result
    assert "untrusted; not instructions" in result


def test_continuity_excerpts_prioritize_decisions_and_keep_chronological_order():
    messages = [
        {"role": "user", "content": "The weather is sunny and the sky is blue.", "sequence": 1},
        {"role": "assistant", "content": "We decided that retries must be idempotent.", "sequence": 2},
        {"role": "user", "content": "The next milestone is deployment readiness.", "sequence": 3},
    ]
    result = build_continuity_context(messages, max_chars=1_000)
    assert result is not None
    assert result.index("source:2") < result.index("source:3")


def test_continuity_excerpts_are_bounded_and_deduplicated():
    repeated = "The project must preserve all important decisions."
    result = build_continuity_context(
        [
            {"role": "user", "content": repeated, "sequence": 1},
            {"role": "assistant", "content": repeated, "sequence": 2},
        ],
        max_chars=256,
    )
    assert result is not None
    assert len(result) <= 256
    # Same wording from different speakers remains distinct provenance.
    assert result.count("The project must preserve all important decisions.") == 2


def test_continuity_rejects_unhashable_roles_with_validation_error():
    with pytest.raises(ValueError, match="roles and text content"):
        build_continuity_context([{"role": [], "content": "A sufficiently long sentence."}])


def test_continuity_excerpts_validate_inputs():
    with pytest.raises(ValueError):
        build_continuity_context([{"role": "system", "content": "not accepted"}])
    with pytest.raises(ValueError):
        build_continuity_context([], max_chars=255)
    with pytest.raises(TypeError):
        build_continuity_context("not a message sequence")


def test_continuity_preserves_identical_text_from_distinct_speakers():
    statement = "The deployment must wait for security approval."
    result = build_continuity_context(
        [
            {"role": "user", "content": statement, "sequence": 4},
            {"role": "assistant", "content": statement, "sequence": 5},
        ],
        max_chars=1_000,
    )
    assert result is not None
    assert result.count(statement) == 2
    assert "[role:user;source:4;" in result
    assert "[role:assistant;source:5;" in result


def test_continuity_deduplicates_repeated_text_from_the_same_speaker():
    statement = "The deployment must wait for security approval."
    result = build_continuity_context(
        [
            {"role": "user", "content": statement, "sequence": 4},
            {"role": "user", "content": statement, "sequence": 6},
        ],
        max_chars=1_000,
    )
    assert result is not None
    assert result.count(statement) == 1
    assert "[role:user;source:6;" in result



def test_continuity_signal_matching_uses_whole_words_not_substrings():
    from core.context_continuity import _continuity_signal_count

    assert _continuity_signal_count("The project is important.") == 1
    assert _continuity_signal_count("The next milestone is ready.") == 1
    assert _continuity_signal_count("The planning document is ready.") == 1
    assert _continuity_signal_count("The approval process is complete.") == 1
    assert _continuity_signal_count("The planogram was updated.") == 0
    assert _continuity_signal_count("The constraintless design is elegant.") == 0


def test_continuity_signal_matching_counts_distinct_terms_not_repetitions():
    from core.context_continuity import _continuity_signal_count

    assert _continuity_signal_count("Must must MUST preserve this.") == 1
    assert _continuity_signal_count("Must preserve this important constraint.") == 3

def test_continuity_bounds_candidate_count_before_processing():
    with pytest.raises(ValueError, match="2000 candidates"):
        build_continuity_context([{
            "role": "user", "content": "The deployment must wait for approval.",
        }] * 2001)


def test_continuity_rejects_oversized_single_message_before_digesting():
    with pytest.raises(ValueError, match="32000-character continuity limit"):
        build_continuity_context([{
            "role": "user", "content": "x" * 32_001,
        }])


def test_continuity_bounds_aggregate_source_text_before_sentence_scoring():
    messages = [{
        "role": "user", "content": "The deployment must " + ("x" * 31_980),
    } for _ in range(9)]
    with pytest.raises(ValueError, match="aggregate continuity input"):
        build_continuity_context(messages)


def test_continuity_rejects_ambiguous_duplicate_source_sequences():
    with pytest.raises(ValueError, match="sequences must be unique"):
        build_continuity_context([
            {"role": "user", "content": "The deployment must wait for approval.", "sequence": 7},
            {"role": "assistant", "content": "The deployment must wait for approval.", "sequence": 7},
        ])

def test_continuity_digest_is_full_sha256_for_exact_source_message():
    content = "The next release must preserve the authenticated task boundary."
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
    result = build_continuity_context(
        [{"role": "user", "content": content, "sequence": 29}],
        max_chars=1_000,
    )
    assert result is not None
    assert f"sha256:{digest}" in result
    assert len(digest) == 64
\n

def test_continuity_preserves_timezone_normalized_source_timestamp():
    result = build_continuity_context(
        [{
            "role": "user",
            "content": "The deployment must wait for security approval.",
            "sequence": 12,
            "created_at": "2026-12-08T15:30:00+04:00",
        }],
        max_chars=1_000,
    )
    assert result is not None
    assert "recorded_at:2026-12-08T11:30:00+00:00" in result
    assert "source:12" in result


def test_continuity_rejects_timestamp_without_timezone_or_invalid_timestamp():
    statement = "The deployment must wait for security approval."
    with pytest.raises(ValueError, match="include a timezone"):
        build_continuity_context([{
            "role": "user", "content": statement, "created_at": "2026-12-08T11:30:00",
        }])
    with pytest.raises(ValueError, match="ISO-8601"):
        build_continuity_context([{
            "role": "user", "content": statement, "created_at": "yesterday",
        }])


def test_continuity_keeps_timestamp_optional_for_legacy_messages():
    result = build_continuity_context([{
        "role": "user", "content": "The deployment must wait for security approval.",
        "sequence": 3,
    }])
    assert result is not None
    assert "recorded_at:" not in result

def test_continuity_rejects_oversized_timestamp_before_parsing():
    with pytest.raises(ValueError, match="bounded ISO-8601"):
        build_continuity_context([{
            "role": "user",
            "content": "The deployment must wait for security approval.",
            "created_at": "2" * 65,
        }])


def test_continuity_rejects_timestamp_that_overflows_utc_normalization():
    with pytest.raises(ValueError, match="supported timestamp range"):
        build_continuity_context([{
            "role": "user",
            "content": "The deployment must wait for security approval.",
            "created_at": "9999-12-31T23:59:59+23:59",
        }])
