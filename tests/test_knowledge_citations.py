import hashlib
import json
import unittest

from knowledge.citations import (
    KnowledgeCitationError,
    build_knowledge_citation_context,
)


class KnowledgeCitationContextTests(unittest.TestCase):
    def result(self, **overrides):
        value = {
            "citation_format": "yuki-knowledge-citation-v1",
            "citation_id": "a" * 64,
            "source_id": "source-1",
            "relative_path": "docs/guide.md",
            "generation_id": "generation-1",
            "content_sha256": "b" * 64,
            "chunk_id": "chunk-1",
            "chunk_sha256": "c" * 64,
            "chunk_ordinal": 0,
            "byte_start": 0,
            "byte_end": 42,
            "parser_id": "markdown",
            "parser_version": "1",
            "chunker_id": "fixed",
            "chunker_version": "1",
            "text": "not copied into citation metadata",
            "score": 5,
        }
        value.update(overrides)
        identity = {key: value[key] for key in (
            "source_id", "generation_id", "content_sha256", "chunk_id",
            "chunk_sha256", "byte_start", "byte_end",
        )}
        identity["format"] = value["citation_format"]
        value["citation_id"] = hashlib.sha256(json.dumps(
            identity, sort_keys=True, separators=(",", ":"),
            ensure_ascii=False, allow_nan=False,
        ).encode("utf-8")).hexdigest()
        return value

    def test_builds_stable_bounded_citation_and_footnote(self):
        result = self.result()
        context = build_knowledge_citation_context([result])
        self.assertEqual(context["citation_format"], "yuki-knowledge-citation-v1")
        self.assertEqual(context["citations"][0]["reference"], "[K1]")
        self.assertEqual(context["citations"][0]["source"], "docs/guide.md")
        self.assertIn("[K1] docs/guide\\.md", context["footnotes"])
        self.assertNotIn("not copied", context["footnotes"])
        self.assertNotIn("text", context["citations"][0])
        self.assertNotIn("score", context["citations"][0])

    def test_deduplicates_identical_citation_ids(self):
        context = build_knowledge_citation_context([
            self.result(), self.result(relative_path="docs/other.md")
        ])
        self.assertEqual(len(context["citations"]), 1)

    def test_limit_is_bounded_and_applied_in_result_order(self):
        results = [
            self.result(chunk_id=f"chunk-{index}")
            for index in range(3)
        ]
        context = build_knowledge_citation_context(results, limit=2)
        self.assertEqual([item["chunk_id"] for item in context["citations"]],
                         ["chunk-0", "chunk-1"])
        for invalid in (0, 21, True, 1.5):
            with self.subTest(invalid=invalid):
                with self.assertRaises(KnowledgeCitationError):
                    build_knowledge_citation_context(results, limit=invalid)

    def test_rejects_untrusted_or_malformed_evidence(self):
        cases = [
            {"citation_format": "unknown"},
            {"relative_path": "../outside.txt"},
            {"relative_path": "/etc/passwd"},
            {"relative_path": r"docs\\private.txt"},
            {"chunk_ordinal": True},
            {"byte_end": 0},
            {"parser_version": ""},
        ]
        for change in cases:
            with self.subTest(change=change):
                with self.assertRaises(KnowledgeCitationError):
                    build_knowledge_citation_context([self.result(**change)])

    def test_escapes_markdown_in_source_paths(self):
        context = build_knowledge_citation_context([self.result(relative_path="docs/<img>.md")])
        self.assertIn(r"docs/\<img\>\.md", context["footnotes"])
        self.assertNotIn("<img>", context["footnotes"])

    def test_rejects_noncanonical_source_paths(self):
        for path in ("docs//guide.md", "docs/./guide.md", "docs/"):
            with self.subTest(path=path):
                with self.assertRaises(KnowledgeCitationError):
                    build_knowledge_citation_context([self.result(relative_path=path)])

    def test_rejects_control_and_format_characters_in_source_paths(self):
        for path in ("docs/guide\\nforged.md", "docs/guide\\tname.md",
                     "docs/guide\\rname.md", "docs/\\u202Eevil.md"):
            with self.subTest(path=path):
                with self.assertRaisesRegex(KnowledgeCitationError,
                                            "invalid_citation_relative_path"):
                    build_knowledge_citation_context([self.result(relative_path=path)])

    def test_rejects_digest_tampering_and_invalid_duplicate_metadata(self):
        tampered = self.result()
        tampered["citation_id"] = "d" * 64
        with self.assertRaisesRegex(KnowledgeCitationError, "citation_identity_mismatch"):
            build_knowledge_citation_context([tampered])

        valid = self.result()
        invalid_duplicate = self.result(relative_path="../escape.md")
        with self.assertRaisesRegex(KnowledgeCitationError, "invalid_citation_relative_path"):
            build_knowledge_citation_context([valid, invalid_duplicate])

    def test_rejects_invalid_provenance_on_duplicate(self):
        valid = self.result()
        invalid_duplicate = self.result(parser_version="")
        with self.assertRaisesRegex(KnowledgeCitationError, "invalid_citation_parser_version"):
            build_knowledge_citation_context([valid, invalid_duplicate])

    def test_bounds_work_when_results_are_all_duplicates(self):
        class CountingResults:
            def __init__(self):
                self.count = 0
            def __iter__(self):
                while True:
                    self.count += 1
                    yield self.result_value
            result_value = None

        values = CountingResults()
        values.result_value = self.result()
        context = build_knowledge_citation_context(values)
        self.assertEqual(len(context["citations"]), 1)
        self.assertEqual(values.count, 200)

    def test_rejects_non_result_inputs(self):
        for value in ("text", b"bytes", {"not": "a result"}, [None]):
            with self.subTest(value=value):
                with self.assertRaises(KnowledgeCitationError):
                    build_knowledge_citation_context(value)


if __name__ == "__main__":
    unittest.main()
