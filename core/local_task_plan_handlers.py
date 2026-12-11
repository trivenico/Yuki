"""Bounded local handlers for plans over explicitly supplied or indexed evidence.

These handlers perform no network, filesystem, account, or model-provider I/O.
They only structure caller-supplied evidence and produce a deterministic report.
"""
from __future__ import annotations

from collections.abc import Mapping
import hashlib
from typing import Any



def retrieve_indexed_evidence(searchable_memory, goal: str, *, allowed_source_ids: set[str] | None = None) -> list[dict[str, str]]:
    """Retrieve only imported, hash-verified chunks created by KnowledgeIndexer."""
    if not isinstance(goal, str) or not goal.strip() or len(goal) > 2000:
        raise ValueError("goal must be non-empty bounded text")
    if searchable_memory is None:
        return []
    evidence = []
    for item in searchable_memory.search(
        goal, limit=20, allowed_source_ids=allowed_source_ids,
    ):
        if not isinstance(item, Mapping):
            continue
        if allowed_source_ids is not None and item.get("id") not in allowed_source_ids:
            continue
        text_value = item.get("text")
        if (
            item.get("category") != "lesson"
            or item.get("provenance") != "imported"
            or item.get("claim_key") != "knowledge_chunk_sha256"
            or not isinstance(text_value, str)
            or not text_value.startswith("Source: ")
            or "\n" not in text_value
        ):
            continue
        source_line, content = text_value.split("\n", 1)
        source_name = source_line[len("Source: "):].strip()
        source_id = item.get("id")
        expected_hash = item.get("claim_value")
        if (
            not source_name or not content.strip()
            or not isinstance(source_id, str) or not source_id
            or not isinstance(expected_hash, str) or len(expected_hash) != 64
            or hashlib.sha256(content.encode("utf-8")).hexdigest() != expected_hash
        ):
            continue
        evidence.append({
            "source": "workspace-index:" + source_name[:140],
            "source_id": source_id,
            "content": content.strip()[:1200],
            "content_sha256": expected_hash,
        })
        if len(evidence) >= 12:
            break
    return evidence

def _evidence_items(context: Mapping[str, Any]) -> list[dict[str, str]]:
    raw = context.get("evidence", [])
    if not isinstance(raw, list) or len(raw) > 12:
        raise ValueError("evidence must be a list containing at most 12 items")
    normalized: list[dict[str, str]] = []
    for item in raw:
        if not isinstance(item, Mapping):
            raise ValueError("each evidence item must be a mapping")
        if set(item) not in (
            {"source", "content"},
            {"source", "content", "source_id", "content_sha256"},
        ):
            raise ValueError("evidence item has unsupported or incomplete fields")
        source, content = item["source"], item["content"]
        if (not isinstance(source, str) or not source.strip() or len(source) > 160
                or not isinstance(content, str) or not content.strip() or len(content) > 1200):
            raise ValueError("evidence source/content is empty or exceeds its size limit")
        normalized_item = {"source": source.strip(), "content": content.strip()}
        if "source_id" in item:
            source_id, digest = item["source_id"], item["content_sha256"]
            if (
                not isinstance(source_id, str) or not source_id.strip() or len(source_id) > 128
                or not isinstance(digest, str) or len(digest) != 64
                or any(char not in "0123456789abcdef" for char in digest)
                or hashlib.sha256(content.strip().encode("utf-8")).hexdigest() != digest
            ):
                raise ValueError("indexed evidence source identity or digest is malformed")
            normalized_item.update({"source_id": source_id, "content_sha256": digest})
        normalized.append(normalized_item)
    return normalized


def research_supplied_evidence(*, step: Mapping[str, Any], context: Mapping[str, Any],
                               prior_results: Mapping[str, Any], cancel_check,
                               task_id: str, idempotency_key: str) -> dict[str, Any]:
    """Organize only supplied evidence; never imply that external research occurred."""
    if cancel_check():
        return {"status": "cancelled"}
    evidence = _evidence_items(context)
    if not evidence:
        output = (
            "No source material was supplied. This step did not access the web, "
            "local files, or external services. Provide up to 12 evidence items "
            "with a source label and content to enable evidence-based analysis."
        )
    else:
        output = (
            f"Organized {len(evidence)} user-supplied evidence item(s). "
            "The material is unverified input from explicitly supplied or owner-approved "
            "workspace-indexed sources; no independent source checks were performed."
        )
    return {
        "status": "completed",
        "kind": "supplied_evidence_inventory",
        "output": output,
        "evidence": evidence,
        "evidence_count": len(evidence),
        "external_research_performed": False,
    }


def summarize_supplied_evidence(*, step: Mapping[str, Any], context: Mapping[str, Any],
                                prior_results: Mapping[str, Any], cancel_check,
                                task_id: str, idempotency_key: str) -> dict[str, Any]:
    """Create a bounded report from the durable research-step result."""
    if cancel_check():
        return {"status": "cancelled"}
    record = prior_results.get("research")
    if not isinstance(record, Mapping) or not isinstance(record.get("result"), Mapping):
        raise ValueError("the research dependency result is unavailable")
    research = record["result"]
    evidence = research.get("evidence")
    if not isinstance(evidence, list) or len(evidence) > 12:
        raise ValueError("the research dependency evidence is malformed")
    lines = [
        "Evidence report",
        str(research.get("output", "No research-step summary is available.")),
        f"Evidence items: {len(evidence)}",
    ]
    for index, item in enumerate(evidence, start=1):
        if not isinstance(item, Mapping):
            raise ValueError("the research dependency contains malformed evidence")
        source_identity = (
            f" [source_id={item['source_id']} sha256={item['content_sha256']}]"
            if "source_id" in item else ""
        )
        lines.append(f"{index}. {item['source']}{source_identity}: {item['content']}")
    lines.append("Limitations: evidence was explicitly supplied or retrieved from the owner-approved local workspace index; it was not independently verified.")
    report = "\n".join(lines)
    if len(report) > 12_000:
        raise ValueError("generated evidence report exceeds its output limit")
    return {
        "status": "completed",
        "kind": "evidence_report",
        "output": report,
        "evidence_count": len(evidence),
        "external_research_performed": False,
        "verification_status": "not_independently_verified",
    }


def build_local_task_plan_registry():
    """Return the reviewed local handler map and exact capability declarations."""
    return (
        {
            "research": research_supplied_evidence,
            "summary": summarize_supplied_evidence,
        },
        {
            "research": ("research",),
            "summary": ("reporting",),
        },
    )
