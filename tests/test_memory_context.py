import unittest

from core.memory_context import MemoryContextError, build_memory_context_provider_result, build_memory_context_system_text


class MemoryContextTests(unittest.TestCase):
    class Memory:
        context_enabled = True

        def __init__(self, entries):
            self.entries = entries
            self.calls = []

        def context_entries(self, *, query, limit):
            self.calls.append((query, limit))
            return self.entries

    def test_disabled_memory_is_noop(self):
        memory = self.Memory([])
        memory.context_enabled = False
        self.assertIsNone(build_memory_context_system_text(memory, "query"))
        self.assertEqual(memory.calls, [])

    def test_enabled_memory_is_bounded_and_untrusted(self):
        memory = self.Memory([{"category": "preference", "text": "Use concise answers"}])
        result = build_memory_context_system_text(memory, "current task", max_chars=1000)
        self.assertIn("\n\n", result)
        self.assertIn("untrusted reference data", result)
        self.assertIn("Use concise answers", result)
        self.assertEqual(memory.calls, [("current task", 10)])

    def test_drops_lowest_ranked_entries_to_respect_character_budget(self):
        memory = self.Memory([
            {"category": "note", "text": "A" * 1000},
            {"category": "note", "text": "B" * 1000},
        ])
        result = build_memory_context_system_text(memory, "query", max_chars=1500)
        self.assertLessEqual(len(result), 1500)
        self.assertIn("A" * 100, result)
        self.assertNotIn("B" * 100, result)

    def test_memory_context_preserves_source_identity_and_owner_provenance(self):
        memory = self.Memory([{
            "id": "mem-123",
            "category": "preference",
            "provenance": "owner_confirmed",
            "confidence": 1.0,
            "created_at": "2026-12-01T10:00:00+00:00",
            "text": "Use concise technical answers",
        }])
        result = build_memory_context_system_text(memory, "concise technical answers", max_chars=1200)
        self.assertIn('"id":"mem-123"', result)
        self.assertIn('"provenance":"owner_confirmed"', result)
        self.assertIn('"confidence":1.0', result)
        self.assertIn('"created_at":"2026-12-01T10:00:00+00:00"', result)

    def test_context_exposes_correction_lineage_without_old_text(self):
        memory = self.Memory([{
            "id": "mem-corrected",
            "category": "preference",
            "provenance": "owner_confirmed",
            "confidence": 1.0,
            "created_at": "2026-12-01T10:00:00+00:00",
            "updated_at": "2026-12-08T10:00:00+00:00",
            "correction_history": [
                {"text": "I prefer tea", "category": "preference", "recorded_at": "2026-12-02T10:00:00+00:00"}
            ],
            "text": "I prefer coffee",
        }])
        result = build_memory_context_system_text(memory, "coffee preference", max_chars=1800)
        self.assertIn('"correction_count":1', result)
        self.assertIn('"updated_at":"2026-12-08T10:00:00+00:00"', result)
        self.assertIn('"text":"I prefer coffee"', result)
        self.assertNotIn("I prefer tea", result)

    def test_memory_recorded_timestamps_must_be_timezone_aware_iso8601(self):
        for field, value in (
            ("created_at", "not-a-timestamp"),
            ("updated_at", "2026-12-08T10:00:00"),
        ):
            memory = self.Memory([{
                "id": "mem-invalid-time", "category": "note",
                "text": "A saved fact", field: value,
            }])
            with self.subTest(field=field), self.assertRaises(MemoryContextError):
                build_memory_context_system_text(memory, "saved fact")

    def test_memory_update_timestamp_cannot_predate_creation(self):
        memory = self.Memory([{
            "id": "mem-reversed-time", "category": "note",
            "created_at": "2026-12-08T10:00:00+00:00",
            "updated_at": "2026-12-07T10:00:00+00:00",
            "text": "A saved fact",
        }])
        with self.assertRaisesRegex(MemoryContextError, "predates creation"):
            build_memory_context_system_text(memory, "saved fact")

    def test_correction_history_timestamps_must_fit_record_lifecycle(self):
        cases = (
            ("2026-11-30T10:00:00+00:00", "2026-12-08T10:00:00+00:00",
             "2026-11-30T12:00:00+00:00", "predates creation"),
            ("2026-12-01T10:00:00+00:00", "2026-12-08T10:00:00+00:00",
             "2026-12-09T12:00:00+00:00", "postdates last update"),
        )
        for created_at, updated_at, recorded_at, message in cases:
            memory = self.Memory([{
                "id": "mem-lineage-time", "category": "note",
                "created_at": created_at, "updated_at": updated_at,
                "correction_history": [{
                    "text": "Previous fact", "category": "note",
                    "recorded_at": recorded_at,
                }],
                "text": "Current fact",
            }])
            with self.subTest(message=message), self.assertRaisesRegex(
                MemoryContextError, message,
            ):
                build_memory_context_system_text(memory, "current fact")

    def test_memory_timestamps_outside_utc_range_fail_closed(self):
        cases = (
            {
                "id": "mem-created-overflow", "category": "note",
                "created_at": "0001-01-01T00:00:00+23:59",
                "text": "A saved fact",
            },
            {
                "id": "mem-correction-overflow", "category": "note",
                "created_at": "0001-01-01T00:00:00+00:00",
                "updated_at": "0001-01-02T00:00:00+00:00",
                "correction_history": [{
                    "text": "Previous fact", "category": "note",
                    "recorded_at": "0001-01-01T00:00:00+23:59",
                }],
                "text": "Current fact",
            },
        )
        for entry in cases:
            with self.subTest(entry=entry["id"]):
                with self.assertRaisesRegex(MemoryContextError, "out-of-range"):
                    build_memory_context_system_text(
                        self.Memory([entry]), "saved fact",
                    )


    def test_correction_history_timestamps_must_be_chronological(self):
        memory = self.Memory([{
            "id": "mem-lineage-order", "category": "note",
            "created_at": "2026-12-01T00:00:00+00:00",
            "updated_at": "2026-12-08T00:00:00+00:00",
            "correction_history": [
                {"text": "First fact", "category": "note",
                 "recorded_at": "2026-12-05T00:00:00+00:00"},
                {"text": "Second fact", "category": "note",
                 "recorded_at": "2026-12-04T00:00:00+00:00"},
            ],
            "text": "Current fact",
        }])
        with self.assertRaisesRegex(MemoryContextError, "not chronological"):
            build_memory_context_system_text(memory, "current fact")

    def test_invalid_correction_lineage_metadata_fails_closed(self):
        entry = {
            "id": "mem-invalid-lineage", "category": "note",
            "text": "A valid current fact", "correction_history": [{"text": "x"}] * 21,
        }
        with self.assertRaises(MemoryContextError):
            build_memory_context_system_text(self.Memory([entry]), "current fact")

    def test_invalid_memory_provenance_metadata_fails_closed(self):
        for metadata in (
            {"provenance": "model_inferred"},
            {"confidence": float("nan")},
            {"id": "x" * 129},
        ):
            with self.subTest(metadata=metadata):
                entry = {"category": "note", "text": "A valid saved note", **metadata}
                with self.assertRaises(MemoryContextError):
                    build_memory_context_system_text(self.Memory([entry]), "saved note")

    def test_duplicate_text_preserves_distinct_memory_provenance(self):
        memory = self.Memory([
            {"id": "mem-preference", "category": "preference",
             "provenance": "owner_explicit", "text": "Use concise answers"},
            {"id": "mem-lesson", "category": "lesson",
             "provenance": "imported", "text": "  USE CONCISE ANSWERS  "},
        ])
        result = build_memory_context_system_text(memory, "concise answers", max_chars=1800)
        self.assertIn('"id":"mem-preference"', result)
        self.assertIn('"id":"mem-lesson"', result)
        self.assertIn('"category":"preference"', result)
        self.assertIn('"category":"lesson"', result)
        self.assertIn('"provenance":"owner_explicit"', result)
        self.assertIn('"provenance":"imported"', result)
        assert result.count('"duplicate_content_count":2') == 2
        assert result.count('"content_sha256":') == 2

    def test_memory_context_contains_data_not_duplicate_persona_instructions(self):
        memory = self.Memory([{"category": "note", "text": "Project Yuki uses durable checkpoints."}])
        result = build_memory_context_system_text(memory, "durable checkpoints", max_chars=1200)
        self.assertTrue(result.startswith("The following JSON contains user-saved memory notes."))
        self.assertNotIn("You are Yuki.", result)
        self.assertIn('"category":"note"', result)

    def test_invalid_entries_fail_closed(self):
        for entries in ([{"category": "secret", "text": "x"}], [{"category": "note", "text": ""}], [None], [{"category": "note", "text": "x" * 32_001}]):
            with self.subTest(entries=entries):
                with self.assertRaises(MemoryContextError):
                    build_memory_context_system_text(self.Memory(entries), "query")

    def test_retrieval_failure_fails_closed(self):
        class Broken:
            context_enabled = True
            def context_entries(self, *, query, limit):
                raise RuntimeError("private data")
        with self.assertRaisesRegex(MemoryContextError, "no model request was sent"):
            build_memory_context_system_text(Broken(), "query")


    def test_context_marks_possible_conflicts_without_choosing_a_winner(self):
        class ConflictMemory(self.Memory):
            def contradiction_candidates(self, *, min_overlap, limit):
                self.conflict_args = (min_overlap, limit)
                return [{
                    "left_id": "mem-like", "right_id": "mem-avoid",
                    "signals": ["opposing_terms"],
                }]

        memory = ConflictMemory([
            {"id": "mem-like", "category": "preference", "provenance": "owner_explicit",
             "text": "I prefer tea in the morning"},
            {"id": "mem-avoid", "category": "preference", "provenance": "owner_confirmed",
             "text": "I avoid tea in the morning"},
        ])
        result = build_memory_context_system_text(memory, "tea morning", max_chars=2400)
        self.assertIn('"conflict_status":"possible_conflict"', result)
        self.assertIn('"conflict_signals":["opposing_terms"]', result)
        self.assertIn('"provenance":"owner_confirmed"', result)
        self.assertIn('"provenance":"owner_explicit"', result)
        self.assertEqual(memory.conflict_args, (0.5, 100))
        self.assertNotIn("winner", result)

    def test_conflict_metadata_failure_fails_closed(self):
        class BrokenConflictMemory(self.Memory):
            def contradiction_candidates(self, *, min_overlap, limit):
                raise RuntimeError("private conflict details")

        memory = BrokenConflictMemory([
            {"id": "mem-1", "category": "note", "text": "The current deployment region is east."},
        ])
        with self.assertRaisesRegex(MemoryContextError, "no model request was sent"):
            build_memory_context_system_text(memory, "deployment region")

    def test_context_limits_are_validated(self):
        memory = self.Memory([])
        for kwargs in ({"max_entries": 0}, {"max_entries": 11}, {"max_chars": 255}, {"max_chars": 8001}):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ValueError):
                    build_memory_context_system_text(memory, "query", **kwargs)




    def test_context_labels_historical_and_future_intent_without_rewriting_text(self):
        memory = self.Memory([
            {"id": "mem-old", "category": "note", "text": "I used to work in Berlin"},
            {"id": "mem-plan", "category": "note", "text": "I plan to move to Berlin"},
            {"id": "mem-ambiguous", "category": "note", "text": "I worked in Berlin"},
        ])
        result = build_memory_context_system_text(memory, "Berlin work move", max_chars=3000)
        self.assertIn('"temporal_status":"historical"', result)
        self.assertIn('"temporal_status":"future_intent"', result)
        self.assertIn('"temporal_status":"current_or_unspecified"', result)
        self.assertIn('"text":"I used to work in Berlin"', result)
        self.assertIn('"text":"I plan to move to Berlin"', result)

    def test_expired_memories_are_not_injected_into_model_context(self):
        memory = self.Memory([{
            "id": "mem-expired", "category": "note",
            "text": "The temporary deployment token is alpha",
            "expires_at": "2020-01-01T00:00:00+00:00",
        }])
        self.assertIsNone(build_memory_context_system_text(
            memory, "temporary deployment token", max_chars=1600,
        ))

    def test_explicitly_superseded_fact_is_suppressed_when_successor_is_retrieved(self):
        memory = self.Memory([
            {"id": "mem-old", "category": "note", "text": "Office is in London",
             "superseded_by": "mem-new"},
            {"id": "mem-new", "category": "note", "text": "Office is in Manchester",
             "supersedes": "mem-old"},
        ])
        result = build_memory_context_system_text(memory, "office location", max_chars=2200)
        self.assertIn("Office is in Manchester", result)
        self.assertNotIn("Office is in London", result)

    def test_long_supersession_chain_does_not_depend_on_python_recursion_depth(self):
        entries = [{
            "id": f"mem-{index}", "category": "note",
            "text": f"Office location history record {index}",
            **({"supersedes": f"mem-{index - 1}"} if index else {}),
        } for index in range(1_200)]
        result = build_memory_context_system_text(
            self.Memory(entries), "Office location history", max_chars=6000,
        )
        self.assertIsNotNone(result)
        self.assertIn('"id":"mem-1199"', result)
        self.assertNotIn('"id":"mem-0"', result)

    def test_unresolved_supersession_never_revives_the_old_fact(self):
        memory = self.Memory([{
            "id": "mem-old", "category": "note",
            "text": "Office is in London", "superseded_by": "mem-new",
        }])
        result = build_memory_context_system_text(memory, "office location", max_chars=1800)
        self.assertIsNone(result)

    def test_superseded_fact_is_suppressed_when_successor_is_not_retrieved(self):
        memory = self.Memory([
            {"id": "mem-old", "category": "note", "text": "Office is in London",
             "superseded_by": "mem-new"},
            {"id": "mem-other", "category": "note", "text": "Project uses Python"},
        ])
        result = build_memory_context_system_text(
            memory, "project uses python", max_chars=1800,
        )
        self.assertIn("Project uses Python", result)
        self.assertNotIn("Office is in London", result)


    def test_temporal_and_provenance_priority_breaks_relevance_ties(self):
        memory = self.Memory([
            {"id": "mem-historical", "category": "note", "provenance": "owner_explicit",
             "text": "I used to live in Bristol"},
            {"id": "mem-current", "category": "note", "provenance": "legacy_unknown",
             "text": "I live in Bristol"},
        ])
        result = build_memory_context_system_text(memory, "Bristol live", max_chars=2400)
        self.assertLess(result.index("I live in Bristol"), result.index("I used to live in Bristol"))

    def test_invalid_expiry_metadata_fails_closed(self):
        memory = self.Memory([{
            "id": "mem-expiry", "category": "note", "text": "A saved fact",
            "expires_at": "2026-12-10T00:00:00",
        }])
        with self.assertRaisesRegex(MemoryContextError, "temporal metadata"):
            build_memory_context_system_text(memory, "saved fact")

    def test_context_preserves_explicit_supersession_relationship(self):
        memory = self.Memory([
            {"id": "mem-old", "category": "note", "text": "Office is in London", "superseded_by": "mem-new"},
            {"id": "mem-new", "category": "note", "text": "Office is in Manchester", "supersedes": "mem-old"},
        ])
        result = build_memory_context_system_text(memory, "office location", max_chars=2400)
        self.assertNotIn('"text":"Office is in London"', result)
        self.assertIn('"supersedes":"mem-old"', result)
        self.assertIn('"supersession_status":"successor_record"', result)
        self.assertIn('"text":"Office is in Manchester"', result)

    def test_unretrieved_supersession_target_is_labelled_uncertain_not_deleted(self):
        memory = self.Memory([{
            "id": "mem-current", "category": "note", "text": "Current office location",
            "supersedes": "mem-older",
        }])
        result = build_memory_context_system_text(memory, "office location", max_chars=1600)
        self.assertIn('"supersedes_context_status":"reference_not_in_retrieved_context"', result)

    def test_self_referential_supersession_fails_closed(self):
        memory = self.Memory([{
            "id": "mem-self", "category": "note", "text": "A fact",
            "superseded_by": "mem-self",
        }])
        with self.assertRaisesRegex(MemoryContextError, "supersession metadata"):
            build_memory_context_system_text(memory, "fact")


    def test_duplicate_memory_source_ids_fail_closed(self):
        memory = self.Memory([
            {"id": "mem-duplicate", "category": "note", "text": "First fact"},
            {"id": "mem-duplicate", "category": "note", "text": "Second fact"},
        ])
        with self.assertRaisesRegex(MemoryContextError, "duplicate source identifiers"):
            build_memory_context_system_text(memory, "fact")

    def test_noncanonical_memory_lineage_ids_fail_closed(self):
        for metadata in (
            {"id": " mem-padded"},
            {"id": "mem-control\\n"},
            {"id": "mem-valid", "supersedes": " mem-old"},
            {"id": "mem-valid", "superseded_by": "mem-old\\t"},
        ):
            with self.subTest(metadata=metadata):
                entry = {"category": "note", "text": "A valid memory fact", **metadata}
                with self.assertRaises(MemoryContextError):
                    build_memory_context_system_text(self.Memory([entry]), "memory fact")

    def test_conflict_peer_outside_retrieved_context_is_explicitly_labelled(self):
        class ConflictMemory(self.Memory):
            def contradiction_candidates(self, *, min_overlap, limit):
                return [{
                    "left_id": "mem-visible", "right_id": "mem-not-retrieved",
                    "signals": ["opposing_terms"],
                }]

        memory = ConflictMemory([{
            "id": "mem-visible", "category": "note",
            "text": "The deployment region is east.",
        }])
        result = build_memory_context_system_text(
            memory, "deployment region", max_chars=1800,
        )
        self.assertIn('"conflict_status":"possible_conflict"', result)
        self.assertIn(
            '"conflict_peer_context_status":"reference_not_in_model_context"',
            result,
        )
        self.assertNotIn("mem-not-retrieved", result)

    def test_conflict_peer_is_labelled_when_both_records_reach_model_context(self):
        class ConflictMemory(self.Memory):
            def contradiction_candidates(self, *, min_overlap, limit):
                return [{
                    "left_id": "mem-east", "right_id": "mem-west",
                    "signals": ["opposing_terms"],
                }]

        memory = ConflictMemory([
            {"id": "mem-east", "category": "note", "text": "Deployment region is east."},
            {"id": "mem-west", "category": "note", "text": "Deployment region is west."},
        ])
        result = build_memory_context_system_text(
            memory, "deployment region", max_chars=2400,
        )
        self.assertEqual(
            result.count('"conflict_peer_context_status":"linked_record_in_model_context"'),
            2,
        )

    def test_conflict_metadata_rejects_noncanonical_peer_identifiers(self):
        for invalid_id in (" mem-peer", "mem-peer ", "mem-peer\n"):
            class ConflictMemory(self.Memory):
                def contradiction_candidates(self, *, min_overlap, limit):
                    return [{
                        "left_id": "mem-visible", "right_id": invalid_id,
                        "signals": ["opposing_terms"],
                    }]

            memory = ConflictMemory([{
                "id": "mem-visible", "category": "note",
                "text": "The deployment region is east.",
            }])
            with self.subTest(invalid_id=invalid_id):
                with self.assertRaisesRegex(MemoryContextError, "malformed conflict metadata"):
                    build_memory_context_system_text(
                        memory, "deployment region", max_chars=1800,
                    )



    def test_malformed_correction_lineage_fails_closed_before_context_selection(self):
        invalid_revisions = (
            {"text": "old fact", "category": ["note"], "recorded_at": "2026-01-01T00:00:00+00:00"},
            {"text": "old fact", "category": "note", "provenance": ["owner_confirmed"], "recorded_at": "2026-01-01T00:00:00+00:00"},
            {"text": "old fact", "category": "note", "recorded_at": "2026-01-01T00:00:00"},
            {"text": "old fact", "category": "note", "recorded_at": "not-a-timestamp"},
            {"text": " old fact ", "category": "note", "recorded_at": "2026-01-01T00:00:00+00:00"},
            {"text": "old fact", "category": "note", "recorded_at": "2026-01-01T00:00:00+00:00", "confidence": float("nan")},
        )
        for revision in invalid_revisions:
            memory = self.Memory([{
                "id": "mem-lineage", "category": "note", "text": "Current fact",
                "correction_history": [revision],
            }])
            with self.subTest(revision=revision):
                with self.assertRaises(MemoryContextError):
                    build_memory_context_system_text(memory, "current fact")


    def test_memory_context_exposes_deterministic_age_without_claiming_current_truth(self):
        from datetime import datetime, timezone

        memory = self.Memory([{
            "id": "mem-aged", "category": "note",
            "created_at": "2026-12-01T10:00:00+04:00",
            "updated_at": "2026-12-08T10:00:00+04:00",
            "text": "The office is in London",
        }])
        result = build_memory_context_system_text(
            memory, "office location", max_chars=1800,
            now=datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc),
        )
        self.assertIn('"freshness_as_of":"2026-12-09T10:00:00+00:00"', result)
        self.assertIn('"age_basis":"updated_at"', result)
        self.assertIn('"age_seconds":100800', result)
        self.assertIn('"temporal_status":"current_or_unspecified"', result)

    def test_memory_context_marks_age_unknown_when_source_has_no_timestamp(self):
        from datetime import datetime, timezone

        memory = self.Memory([{
            "id": "mem-undated", "category": "note", "text": "An undated saved fact",
        }])
        result = build_memory_context_system_text(
            memory, "saved fact", max_chars=1800,
            now=datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc),
        )
        self.assertIn('"age_basis":"unknown"', result)
        self.assertIn('"age_seconds":null', result)

    def test_memory_context_rejects_naive_freshness_reference_time(self):
        from datetime import datetime

        memory = self.Memory([{"category": "note", "text": "A saved fact"}])
        with self.assertRaisesRegex(ValueError, "timezone-aware"):
            build_memory_context_system_text(
                memory, "saved fact", now=datetime(2026, 12, 9, 10, 0),
            )

    def test_forward_supersession_pointer_retires_predecessor_without_reciprocal_field(self):
        memory = self.Memory([
            {"id": "mem-old", "category": "note", "text": "Office is in London"},
            {"id": "mem-new", "category": "note", "text": "Office is in Manchester",
             "supersedes": "mem-old"},
        ])
        result = build_memory_context_system_text(memory, "office location", max_chars=2400)
        self.assertNotIn('"text":"Office is in London"', result)
        self.assertIn('"text":"Office is in Manchester"', result)

    def test_unresolved_superseded_by_reference_never_revives_predecessor(self):
        memory = self.Memory([{
            "id": "mem-old", "category": "note", "text": "Office is in London",
            "superseded_by": "mem-not-retrieved",
        }])
        result = build_memory_context_system_text(memory, "office location", max_chars=1800)
        self.assertIsNone(result)

    def test_conflicting_successors_retire_predecessor_and_mark_ambiguity(self):
        memory = self.Memory([
            {"id": "mem-old", "category": "note", "text": "Office is in London"},
            {"id": "mem-new-a", "category": "note", "text": "Office is in Manchester",
             "supersedes": "mem-old"},
            {"id": "mem-new-b", "category": "note", "text": "Office is in Bristol",
             "supersedes": "mem-old"},
        ])
        result = build_memory_context_system_text(memory, "office location", max_chars=2400)
        self.assertNotIn('"text":"Office is in London"', result)
        self.assertNotIn('"text":"Office is in Manchester"', result)
        self.assertNotIn('"text":"Office is in Bristol"', result)

    def test_structured_memory_claim_carries_provider_bound_temporal_provenance(self):
        from datetime import datetime, timezone

        memory = self.Memory([{
            "id": "mem-claim",
            "category": "preference",
            "created_at": "2026-12-01T10:00:00+00:00",
            "updated_at": "2026-12-08T10:00:00+00:00",
            "claim_key": "response.style",
            "claim_value": "concise",
            "text": "The owner prefers concise answers.",
        }])
        result = build_memory_context_provider_result(
            memory, "response style", max_chars=2400,
            now=datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc),
        )
        self.assertEqual(result.source, "owner_memory")
        self.assertEqual(len(result.claims), 1)
        self.assertEqual(result.claims[0]["source_record_id"], "mem-claim")
        temporal = result.claims[0]["temporal_evidence"]
        self.assertEqual(temporal["source"], result.source)
        self.assertEqual(temporal["age_basis"], "record_updated_at")
        self.assertEqual(temporal["record_updated_at"], "2026-12-08T10:00:00+00:00")

    def test_reciprocal_pointer_mismatch_taints_later_successors(self):
        memory = self.Memory([
            {"id": "mem-old", "category": "note", "text": "Office fact original",
             "superseded_by": "mem-next"},
            {"id": "mem-other", "category": "note", "text": "Office fact other"},
            {"id": "mem-next", "category": "note", "text": "Office fact next",
             "supersedes": "mem-other"},
            {"id": "mem-tail", "category": "note", "text": "Office fact tail",
             "supersedes": "mem-next"},
            {"id": "mem-unrelated", "category": "note", "text": "Project language is Python"},
        ])
        result = build_memory_context_system_text(
            memory, "office fact project language", max_chars=3000,
        )
        self.assertIsNotNone(result)
        self.assertNotIn("Office fact original", result)
        self.assertNotIn("Office fact next", result)
        self.assertNotIn("Office fact tail", result)
        self.assertIn("Project language is Python", result)

    def test_many_to_one_supersession_references_taint_shared_successor_chain(self):
        memory = self.Memory([
            {"id": "mem-old-a", "category": "note", "text": "Office fact original A",
             "superseded_by": "mem-shared"},
            {"id": "mem-old-b", "category": "note", "text": "Office fact original B",
             "superseded_by": "mem-shared"},
            {"id": "mem-shared", "category": "note", "text": "Office fact shared",
             "supersedes": "mem-old-a"},
            {"id": "mem-tail", "category": "note", "text": "Office fact tail",
             "supersedes": "mem-shared"},
        ])
        result = build_memory_context_system_text(
            memory, "office fact", max_chars=3000,
        )
        self.assertIsNone(result)

    def test_successors_downstream_of_branching_supersession_conflict_are_not_revived(self):
        memory = self.Memory([
            {"id": "mem-old", "category": "note", "text": "Office fact original"},
            {"id": "mem-branch-a", "category": "note", "text": "Office fact branch A",
             "supersedes": "mem-old"},
            {"id": "mem-branch-b", "category": "note", "text": "Office fact branch B",
             "supersedes": "mem-old"},
            {"id": "mem-descendant", "category": "note", "text": "Office fact descendant",
             "supersedes": "mem-branch-a"},
        ])
        result = build_memory_context_system_text(
            memory, "office fact", max_chars=2400,
        )
        self.assertIsNone(result)

    def test_successors_downstream_of_supersession_cycle_are_not_revived(self):
        memory = self.Memory([
            {"id": "mem-a", "category": "note", "text": "Office fact A",
             "supersedes": "mem-b"},
            {"id": "mem-b", "category": "note", "text": "Office fact B",
             "supersedes": "mem-a"},
            {"id": "mem-c", "category": "note", "text": "Office fact C",
             "supersedes": "mem-b"},
            {"id": "mem-d", "category": "note", "text": "Office fact D",
             "supersedes": "mem-c"},
        ])
        result = build_memory_context_system_text(
            memory, "office fact", max_chars=2400,
        )
        self.assertIsNone(result)

    def test_supersession_cycle_excludes_all_cyclic_records(self):
        memory = self.Memory([
            {"id": "mem-a", "category": "note", "text": "Fact A", "supersedes": "mem-b"},
            {"id": "mem-b", "category": "note", "text": "Fact B", "supersedes": "mem-a"},
        ])
        result = build_memory_context_system_text(memory, "fact", max_chars=1800)
        self.assertIsNone(result)


    def test_canonical_unicode_variants_share_duplicate_content_identity(self):
        memory = self.Memory([
            {
                "id": "mem-composed", "category": "note",
                "text": "The café meeting is on Tuesday.",
            },
            {
                "id": "mem-decomposed", "category": "note",
                "text": "The cafe\u0301 meeting is on Tuesday.",
            },
        ])
        result = build_memory_context_system_text(
            memory, "café meeting", max_chars=2400,
        )
        self.assertIsNotNone(result)
        self.assertEqual(result.count('"duplicate_content_count":2'), 2)


if __name__ == "__main__":
    unittest.main()
