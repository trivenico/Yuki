from core.vector_memory import VectorMemory


def test_search_finds_older_allowed_document_outside_recent_200(tmp_path):
    memory = VectorMemory(tmp_path / "memory.json")
    document = memory.remember(
        "Source: handbook.pdf\nPages: 17-18\nThe zephyr calibration protocol "
        "requires quarterly instrument validation.",
        category="lesson",
        provenance="imported",
        claim_key="knowledge_chunk_sha256",
        claim_value="a" * 64,
    )
    for index in range(250):
        memory.remember(
            f"Ordinary unrelated note number {index} about household errands.",
            category="note",
        )

    results = memory.search(
        "zephyr calibration protocol instrument validation",
        limit=5,
        allowed_source_ids={document["id"]},
    )

    assert [item["id"] for item in results] == [document["id"]]


def test_search_applies_allowlist_before_ranking_and_returns_only_allowed_records(tmp_path):
    memory = VectorMemory(tmp_path / "memory.json")
    trusted = memory.remember("trusted lunar telemetry calibration protocol")
    distractor = memory.remember("lunar telemetry calibration protocol unrelated note")

    results = memory.search(
        "lunar telemetry calibration protocol",
        limit=5,
        allowed_source_ids={trusted["id"]},
    )

    assert [item["id"] for item in results] == [trusted["id"]]
    assert distractor["id"] not in {item["id"] for item in results}
