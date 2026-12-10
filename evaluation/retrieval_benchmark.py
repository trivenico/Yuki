"""Privacy-minimizing retrieval benchmark for local and hosted memory adapters.

The evaluator measures retrieval only. It never stores query text or document
content, calls an embedding service, changes memory, or promotes a retriever.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import hashlib
import json
import math
import re
from typing import Callable, Iterable, Mapping, Any

MAX_CASES = 200
MAX_QUERY_CHARS = 4_000
MAX_DOCUMENT_ID_CHARS = 200
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,199}$")


class RetrievalEvaluationError(ValueError):
    """Raised when retrieval benchmark inputs or adapter output are invalid."""


@dataclass(frozen=True, slots=True)
class RetrievalCaseResult:
    case_id: str
    query_sha256: str
    relevant_document_count: int
    retrieved_count: int
    relevant_retrieved_count: int
    recall_at_k: float
    precision_at_k: float
    reciprocal_rank: float
    ndcg_at_k: float
    hit: bool


@dataclass(frozen=True, slots=True)
class RetrievalReport:
    schema_version: int
    benchmark_id: str
    retriever_id: str
    evaluated_at: str
    k: int
    case_count: int
    mean_recall_at_k: float
    mean_precision_at_k: float
    mean_reciprocal_rank: float
    mean_ndcg_at_k: float
    hit_rate: float
    cases: tuple[RetrievalCaseResult, ...]
    report_sha256: str
    provenance: str = "owner_supplied_unverified"
    verified: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, sort_keys=True, indent=2)


def _identifier(value: object, field: str) -> str:
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise RetrievalEvaluationError(f"invalid {field}")
    return value


def _timestamp(value: str | None) -> str:
    if value is None:
        return datetime.now(timezone.utc).isoformat()
    if not isinstance(value, str) or len(value) > 64:
        raise RetrievalEvaluationError("invalid evaluated_at")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise RetrievalEvaluationError("invalid evaluated_at") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise RetrievalEvaluationError("evaluated_at must include a timezone")
    return value


def _rounded(value: float) -> float:
    return round(value, 6)


def _digest(payload: dict[str, Any]) -> str:
    raw = json.dumps(
        payload, ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()




def validate_retrieval_report(report: RetrievalReport) -> bool:
    """Verify report structure, bounded metrics, aggregate consistency, and digest.

    This proves only that the report is internally consistent and unchanged
    since hashing. It does not verify owner judgments, adapter identity, query
    execution, or the truth of retrieved relevance labels.
    """
    if not isinstance(report, RetrievalReport):
        raise RetrievalEvaluationError("report must be a RetrievalReport")
    if type(report.schema_version) is not int or report.schema_version != 1:
        raise RetrievalEvaluationError("unsupported retrieval report schema")
    _identifier(report.benchmark_id, "benchmark_id")
    _identifier(report.retriever_id, "retriever_id")
    _timestamp(report.evaluated_at)
    if type(report.k) is not int or not 1 <= report.k <= 20:
        raise RetrievalEvaluationError("invalid report k")
    if type(report.case_count) is not int or not 1 <= report.case_count <= MAX_CASES:
        raise RetrievalEvaluationError("invalid report case_count")
    if not isinstance(report.cases, tuple) or len(report.cases) != report.case_count:
        raise RetrievalEvaluationError("report cases do not match case_count")
    if report.provenance != "owner_supplied_unverified" or report.verified is not False:
        raise RetrievalEvaluationError("retrieval report provenance is invalid")

    case_ids: list[str] = []
    for case in report.cases:
        if not isinstance(case, RetrievalCaseResult):
            raise RetrievalEvaluationError("invalid retrieval case result")
        case_ids.append(_identifier(case.case_id, "case_id"))
        if not isinstance(case.query_sha256, str) or not re.fullmatch(r"[a-f0-9]{64}", case.query_sha256):
            raise RetrievalEvaluationError("invalid query digest")
        counts = (
            case.relevant_document_count, case.retrieved_count,
            case.relevant_retrieved_count,
        )
        if any(type(value) is not int for value in counts):
            raise RetrievalEvaluationError("retrieval counts must be integers")
        relevant, retrieved, hits = counts
        if relevant < 1 or not 0 <= retrieved <= report.k or not 0 <= hits <= min(relevant, retrieved):
            raise RetrievalEvaluationError("retrieval counts are inconsistent")
        if type(case.hit) is not bool or case.hit is not (hits > 0):
            raise RetrievalEvaluationError("retrieval hit flag is inconsistent")
        expected_recall = _rounded(hits / relevant)
        expected_precision = _rounded(hits / report.k)
        for metric in (case.recall_at_k, case.precision_at_k,
                       case.reciprocal_rank, case.ndcg_at_k):
            if (isinstance(metric, bool) or not isinstance(metric, (int, float))
                    or not math.isfinite(metric) or not 0.0 <= metric <= 1.0):
                raise RetrievalEvaluationError("per-case metric is invalid")
        if case.recall_at_k != expected_recall or case.precision_at_k != expected_precision:
            raise RetrievalEvaluationError("per-case recall or precision is inconsistent")
        for metric in (case.reciprocal_rank, case.ndcg_at_k):
            if (isinstance(metric, bool) or not isinstance(metric, (int, float))
                    or not math.isfinite(metric) or not 0.0 <= metric <= 1.0):
                raise RetrievalEvaluationError("per-case ranking metric is invalid")
        if hits == 0 and (case.reciprocal_rank != 0.0 or case.ndcg_at_k != 0.0):
            raise RetrievalEvaluationError("missed cases cannot have ranking credit")
    if case_ids != sorted(case_ids) or len(set(case_ids)) != len(case_ids):
        raise RetrievalEvaluationError("case IDs must be unique and canonically ordered")

    count = report.case_count
    aggregates = {
        "mean_recall_at_k": _rounded(sum(row.recall_at_k for row in report.cases) / count),
        "mean_precision_at_k": _rounded(sum(row.precision_at_k for row in report.cases) / count),
        "mean_reciprocal_rank": _rounded(sum(row.reciprocal_rank for row in report.cases) / count),
        "mean_ndcg_at_k": _rounded(sum(row.ndcg_at_k for row in report.cases) / count),
        "hit_rate": _rounded(sum(row.hit for row in report.cases) / count),
    }
    for field, expected in aggregates.items():
        actual = getattr(report, field)
        if (isinstance(actual, bool) or not isinstance(actual, (int, float))
                or not math.isfinite(actual) or actual != expected):
            raise RetrievalEvaluationError(f"aggregate {field} is inconsistent")
    if not isinstance(report.report_sha256, str) or not re.fullmatch(r"[a-f0-9]{64}", report.report_sha256):
        raise RetrievalEvaluationError("invalid report digest")
    payload = {
        "schema_version": 1, "benchmark_id": report.benchmark_id,
        "retriever_id": report.retriever_id, "evaluated_at": report.evaluated_at,
        "k": report.k, "case_count": count, **aggregates,
        "cases": [asdict(row) for row in report.cases],
        "provenance": report.provenance, "verified": False,
    }
    if _digest(payload) != report.report_sha256:
        raise RetrievalEvaluationError("retrieval report digest mismatch")
    return True


def evaluate_vector_memory(
    memory: Any,
    cases: Iterable[Mapping[str, Any]],
    *,
    benchmark_id: str = "yuki-memory-baseline",
    retriever_id: str = "yuki-lexical-memory",
    k: int = 5,
    evaluated_at: str | None = None,
) -> RetrievalReport:
    """Evaluate Yuki's existing lexical memory through its public search API.

    The adapter deliberately accepts a memory object instead of importing a
    concrete store, keeping the benchmark independent of persistence details.
    It expects search(query, limit=...) rows with stable memory IDs.
    """
    search = getattr(memory, "search", None)
    if not callable(search):
        raise RetrievalEvaluationError("memory adapter must expose search()")
    return evaluate_retriever(
        cases,
        search,
        benchmark_id=benchmark_id,
        retriever_id=retriever_id,
        k=k,
        evaluated_at=evaluated_at,
    )


def evaluate_retriever(
    cases: Iterable[Mapping[str, Any]],
    search: Callable[..., Iterable[Mapping[str, Any]]],
    *,
    benchmark_id: str,
    retriever_id: str,
    k: int = 5,
    evaluated_at: str | None = None,
) -> RetrievalReport:
    """Evaluate top-k document IDs against owner-supplied relevant-ID judgments.

    Each case has exactly case_id, query, relevant_ids. The search adapter is
    called as search(query, limit=k) and must return mappings with an 'id'.
    Queries, retrieved IDs and relevant IDs are not retained in the report.
    """
    benchmark_id = _identifier(benchmark_id, "benchmark_id")
    retriever_id = _identifier(retriever_id, "retriever_id")
    if type(k) is not int or not 1 <= k <= 20:
        raise RetrievalEvaluationError("k must be an integer between 1 and 20")
    if not callable(search):
        raise RetrievalEvaluationError("search must be callable")
    timestamp = _timestamp(evaluated_at)
    if isinstance(cases, (str, bytes, dict)):
        raise RetrievalEvaluationError("cases must be an iterable of case objects")

    results: list[RetrievalCaseResult] = []
    seen_cases: set[str] = set()
    try:
        iterator = iter(cases)
    except TypeError as exc:
        raise RetrievalEvaluationError("cases must be iterable") from exc

    for item in iterator:
        if len(results) >= MAX_CASES:
            raise RetrievalEvaluationError("benchmark exceeds case limit")
        if not isinstance(item, Mapping) or set(item) != {"case_id", "query", "relevant_ids"}:
            raise RetrievalEvaluationError("each case must contain exactly case_id, query, relevant_ids")
        case_id = _identifier(item["case_id"], "case_id")
        if case_id in seen_cases:
            raise RetrievalEvaluationError("duplicate case_id")
        seen_cases.add(case_id)
        query = item["query"]
        if not isinstance(query, str) or not query.strip() or len(query) > MAX_QUERY_CHARS:
            raise RetrievalEvaluationError("query must be non-empty bounded text")
        relevant_raw = item["relevant_ids"]
        if not isinstance(relevant_raw, (list, tuple, set, frozenset)) or not relevant_raw:
            raise RetrievalEvaluationError("relevant_ids must be a non-empty collection")
        relevant = {_identifier(value, "relevant document ID") for value in relevant_raw}
        if len(relevant) != len(relevant_raw):
            raise RetrievalEvaluationError("duplicate relevant document IDs")

        try:
            retrieved_raw = search(query, limit=k)
        except Exception as exc:
            raise RetrievalEvaluationError("retriever adapter failed") from exc
        if not isinstance(retrieved_raw, (list, tuple)) or len(retrieved_raw) > k:
            raise RetrievalEvaluationError("retriever must return a bounded list or tuple of at most k results")
        retrieved: list[str] = []
        for row in retrieved_raw:
            if not isinstance(row, Mapping) or "id" not in row:
                raise RetrievalEvaluationError("retriever result must contain a document id")
            retrieved.append(_identifier(row["id"], "retrieved document ID"))
        if len(set(retrieved)) != len(retrieved):
            raise RetrievalEvaluationError("retriever returned duplicate document IDs")

        relevant_positions = [index + 1 for index, doc_id in enumerate(retrieved) if doc_id in relevant]
        hits = len(relevant_positions)
        recall = hits / len(relevant)
        precision = hits / k
        reciprocal_rank = 1.0 / relevant_positions[0] if relevant_positions else 0.0
        dcg = sum(1.0 / math.log2(position + 1) for position in relevant_positions)
        ideal_count = min(len(relevant), k)
        ideal_dcg = sum(1.0 / math.log2(position + 1) for position in range(1, ideal_count + 1))
        ndcg = dcg / ideal_dcg if ideal_dcg else 0.0
        results.append(RetrievalCaseResult(
            case_id=case_id,
            query_sha256=hashlib.sha256(query.encode("utf-8")).hexdigest(),
            relevant_document_count=len(relevant),
            retrieved_count=len(retrieved),
            relevant_retrieved_count=hits,
            recall_at_k=_rounded(recall),
            precision_at_k=_rounded(precision),
            reciprocal_rank=_rounded(reciprocal_rank),
            ndcg_at_k=_rounded(ndcg),
            hit=hits > 0,
        ))

    if not results:
        raise RetrievalEvaluationError("benchmark must contain at least one case")
    results.sort(key=lambda row: row.case_id)
    count = len(results)
    aggregates = {
        "mean_recall_at_k": _rounded(sum(row.recall_at_k for row in results) / count),
        "mean_precision_at_k": _rounded(sum(row.precision_at_k for row in results) / count),
        "mean_reciprocal_rank": _rounded(sum(row.reciprocal_rank for row in results) / count),
        "mean_ndcg_at_k": _rounded(sum(row.ndcg_at_k for row in results) / count),
        "hit_rate": _rounded(sum(row.hit for row in results) / count),
    }
    payload = {
        "schema_version": 1, "benchmark_id": benchmark_id,
        "retriever_id": retriever_id, "evaluated_at": timestamp, "k": k,
        "case_count": count, **aggregates,
        "cases": [asdict(row) for row in results],
        "provenance": "owner_supplied_unverified", "verified": False,
    }
    return RetrievalReport(
        schema_version=1, benchmark_id=benchmark_id, retriever_id=retriever_id,
        evaluated_at=timestamp, k=k, case_count=count, **aggregates,
        cases=tuple(results), report_sha256=_digest(payload),
    )


__all__ = [
    "RetrievalCaseResult", "RetrievalEvaluationError", "RetrievalReport",
    "evaluate_retriever", "evaluate_vector_memory", "validate_retrieval_report",
]
