"""Authenticated, opt-in task-result context retrieval.

The caller must explicitly select a task and supply the authenticated owner and
conversation session. Only completed results are exposed, and the rendered
payload remains untrusted reference data.
"""
from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

from core.task_result_context import build_task_result_context
from core.temporal_evidence import build_temporal_evidence
from core.structured_evidence import normalize_source_claims
from core.context_provider_result import ContextProviderResult
from core.task_plan_results import validate_step_result_projection


class TaskResultContextError(RuntimeError):
    """Selected task context was malformed or unsafe; callers must not dispatch."""


def _bounded_result_json(value: Any, *, max_bytes: int) -> Any:
    """Validate adapter output as bounded strict JSON before claim parsing/rendering."""
    remaining_nodes = [8_192]
    remaining_text = [max_bytes]

    def validate(item: Any, depth: int = 0) -> None:
        remaining_nodes[0] -= 1
        if remaining_nodes[0] < 0 or depth > 32:
            raise ValueError("task result exceeds structural limits")
        if isinstance(item, str):
            remaining_text[0] -= len(item)
            if remaining_text[0] < 0:
                raise ValueError("task result exceeds text budget")
            return
        if item is None or isinstance(item, bool):
            return
        if isinstance(item, int):
            if item.bit_length() > 32_768:
                raise ValueError("task result integer exceeds size limit")
            return
        if isinstance(item, float):
            if not math.isfinite(item):
                raise ValueError("task result numbers must be finite")
            return
        if isinstance(item, Mapping):
            for key, nested in item.items():
                if not isinstance(key, str):
                    raise ValueError("task result object keys must be strings")
                remaining_text[0] -= len(key)
                if remaining_text[0] < 0:
                    raise ValueError("task result exceeds text budget")
                validate(nested, depth + 1)
            return
        if isinstance(item, (list, tuple)):
            for nested in item:
                validate(nested, depth + 1)
            return
        raise ValueError("task result must contain only JSON values")

    validate(value)
    encoded = json.dumps(
        value, ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False,
    )
    if len(encoded.encode("utf-8")) > max_bytes:
        raise ValueError("task result exceeds its serialized byte budget")
    return json.loads(encoded)


class TaskResultContextProvider:
    """Resolve one completed task result through TaskStore's owner boundary."""

    def __init__(self, task_store: Any, *, owner_id: str | None = None):
        if owner_id is not None and (
            not isinstance(owner_id, str) or not owner_id
            or owner_id != owner_id.strip() or len(owner_id) > 128
            or any(ord(char) < 32 or ord(char) == 127 for char in owner_id)
        ):
            raise ValueError("owner_id must be canonical non-empty bounded authenticated identity text.")
        self._owner_id = owner_id
        getter = getattr(task_store, "get_for_owner", None)
        if not callable(getter):
            raise TypeError("task_store must provide get_for_owner()")
        self._task_store = task_store

    @property
    def owner_id(self) -> str | None:
        """Authenticated owner binding, when created by an owner-scoped factory."""
        return self._owner_id

    def get_context(
        self,
        task_id: str,
        *,
        owner_id: str,
        session_id: str,
        max_chars: int = 6_000,
    ) -> str | None:
        """Backward-compatible rendered-text interface."""
        result = self.get_context_result(
            task_id, owner_id=owner_id, session_id=session_id, max_chars=max_chars
        )
        return result.rendered_text if result is not None else None

    def get_context_result(
        self,
        task_id: str,
        *,
        owner_id: str,
        session_id: str,
        max_chars: int = 6_000,
    ) -> ContextProviderResult | None:
        """Return context only for the exact authenticated owner/session.

        No task discovery, cross-session lookup, or automatic conversation
        injection is performed by this provider.
        """
        if self._owner_id is not None and owner_id != self._owner_id:
            raise TaskResultContextError("Task-result provider owner does not match the authenticated conversation owner.")
        if type(max_chars) is not int or not 256 <= max_chars <= 16_384:
            raise TaskResultContextError("Selected task context budget must be between 256 and 16384 characters.")
        for name, value, limit in (
            ("task_id", task_id, 160),
            ("owner_id", owner_id, 128),
            ("session_id", session_id, 160),
        ):
            if (
                not isinstance(value, str) or not value.strip()
                or value != value.strip() or len(value) > limit
                or any(ord(char) < 32 or ord(char) == 127 for char in value)
            ):
                raise TaskResultContextError(
                    f"Selected task {name} is not a canonical bounded identifier."
                )
        try:
            task = self._task_store.get_for_owner(
                task_id, owner_id=owner_id, session_id=session_id,
                max_result_bytes=max_chars, include_payload=False,
            )
        except Exception as exc:
            raise TaskResultContextError(
                "Selected task could not be safely resolved; no model request should be sent."
            ) from exc
        if task is None:
            return None
        if not isinstance(task, Mapping):
            raise TaskResultContextError("Task store returned a malformed task record.")
        # get_for_owner is an authorization boundary, but its returned record
        # must independently prove the same scope. This catches adapters that
        # accidentally query globally or drop a session predicate.
        for field, expected in (
            ("task_id", task_id), ("owner_id", owner_id), ("session_id", session_id),
        ):
            actual = task.get(field)
            if (
                not isinstance(actual, str) or actual != expected
                or actual != actual.strip()
                or any(ord(char) < 32 or ord(char) == 127 for char in actual)
            ):
                raise TaskResultContextError(
                    f"Task store returned a record with mismatched or missing {field} identity."
                )
        result_bytes = task.get("result_bytes")
        if type(result_bytes) is not int or result_bytes < 0:
            raise TaskResultContextError("Task store returned invalid result-size metadata.")
        if result_bytes > max_chars:
            raise TaskResultContextError(
                "Selected task result exceeds the retrieval byte budget; no model request should be sent."
            )
        if task.get("status") != "succeeded":
            return None
        if "result" not in task or task["result"] is None:
            return None
        # updated_at is written in the same transaction as the terminal
        # status; for succeeded tasks it is the authoritative completion time.
        created_at, completed_at = task.get("created_at"), task.get("updated_at")
        parsed_lifecycle = {}
        for field, value in (("created_at", created_at), ("completed_at", completed_at)):
            if not isinstance(value, str) or not value.strip() or len(value) > 64:
                raise TaskResultContextError(f"Task store returned invalid {field} lifecycle metadata.")
            try:
                parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            except ValueError as exc:
                raise TaskResultContextError(f"Task store returned invalid {field} lifecycle metadata.") from exc
            if parsed.tzinfo is None or parsed.utcoffset() is None:
                raise TaskResultContextError(f"Task store returned timezone-naive {field} lifecycle metadata.")
            try:
                parsed = parsed.astimezone(timezone.utc)
            except (OverflowError, ValueError) as exc:
                raise TaskResultContextError(
                    f"Task store returned out-of-range {field} lifecycle metadata."
                ) from exc
            parsed_lifecycle[field] = parsed
        if parsed_lifecycle["completed_at"] < parsed_lifecycle["created_at"]:
            raise TaskResultContextError(
                "Task store returned completion metadata earlier than task creation."
            )
        lifecycle = {
            "source": "task_store_lifecycle", "status": "succeeded",
            "created_at": created_at, "completed_at": completed_at,
            "freshness": "not_inferred",
            "interpretation": "age_does_not_establish_current_truth",
            "temporal_evidence": build_temporal_evidence("task_result", event_at=completed_at, created_at=created_at, updated_at=completed_at),
        }
        try:
            # Re-check the actual adapter payload instead of trusting only its
            # result_bytes claim. This protects alternate TaskStore adapters
            # that return a large decoded object with understated size metadata.
            result_payload = _bounded_result_json(task["result"], max_bytes=max_chars)
        except (TypeError, ValueError, RecursionError, OverflowError) as exc:
            raise TaskResultContextError(
                "Selected task result failed strict JSON or resource validation; no model request should be sent."
            ) from exc
        if isinstance(result_payload, dict) and (
            "task_plan_step_results" in result_payload
            or "task_plan_step_result_records_omitted" in result_payload
        ):
            try:
                result_payload["task_plan_step_results"] = validate_step_result_projection(
                    result_payload.get("task_plan_step_results", {}),
                    task_id=task_id,
                    omitted_step_ids=result_payload.get(
                        "task_plan_step_result_records_omitted", [],
                    ),
                )
            except (TypeError, ValueError) as exc:
                raise TaskResultContextError(
                    "Selected task contains invalid task-plan result provenance; no model request should be sent."
                ) from exc
        # Operator-recovered step results must also reconcile to the
        # owner/session-scoped recovery journal. The result envelope alone is
        # not enough: it could otherwise be presented as though a handler ran.
        plan_records = (
            result_payload.get("task_plan_step_results", {})
            if isinstance(result_payload, Mapping) else {}
        )
        recovered_records = [
            record for record in plan_records.values()
            if isinstance(record, Mapping)
            and isinstance(record.get("provenance"), Mapping)
            and record["provenance"].get("origin") == "operator_recovery"
        ] if isinstance(plan_records, Mapping) else []
        if recovered_records:
            events_getter = getattr(self._task_store, "events_for_owner", None)
            if not callable(events_getter):
                raise TaskResultContextError(
                    "Task store cannot verify operator-recovery journal provenance; no model request should be sent."
                )
            recovery_events = []
            after_sequence = 0
            page_size = 200
            max_pages = 10
            journal_complete = False
            try:
                for _ in range(max_pages):
                    page = events_getter(
                        task_id, owner_id=owner_id, session_id=session_id,
                        after_sequence=after_sequence, limit=page_size,
                    )
                    if not isinstance(page, list) or len(page) > page_size:
                        raise ValueError("invalid recovery journal page")
                    previous_sequence = after_sequence
                    for event_record in page:
                        if not isinstance(event_record, Mapping):
                            raise ValueError("invalid recovery journal event")
                        sequence = event_record.get("sequence")
                        if type(sequence) is not int or sequence <= previous_sequence:
                            raise ValueError("non-monotonic recovery journal sequence")
                        if event_record.get("task_id") != task_id:
                            raise ValueError("recovery journal task scope mismatch")
                        previous_sequence = sequence
                    recovery_events.extend(page)
                    if len(recovery_events) > page_size * max_pages:
                        raise ValueError("recovery journal exceeds bounded history")
                    if len(page) < page_size:
                        journal_complete = True
                        break
                    after_sequence = previous_sequence
            except Exception as exc:
                raise TaskResultContextError(
                    "Operator-recovery journal could not be safely resolved; no model request should be sent."
                ) from exc
            if not journal_complete:
                raise TaskResultContextError(
                    "Operator-recovery journal exceeds the bounded verification window; no model request should be sent."
                )
            for record in recovered_records:
                provenance = record["provenance"]
                matching = []
                for event_record in recovery_events:
                    if not isinstance(event_record, Mapping):
                        continue
                    details = event_record.get("details")
                    if (
                        event_record.get("task_id") == task_id
                        and event_record.get("event") == "task_plan_step_recovery_completed"
                        and isinstance(details, Mapping)
                        and details.get("step_id") == record.get("step_id")
                        and details.get("plan_digest") == record.get("plan_digest")
                        and details.get("result_sha256") == record.get("result_sha256")
                        and details.get("recovery_resolution") == "confirmed_completed"
                        and details.get("actor_id") == provenance.get("actor_id")
                        and details.get("resolution_reference") == provenance.get("resolution_reference")
                    ):
                        matching.append(event_record)
                if len(matching) != 1 or type(matching[0].get("sequence")) is not int:
                    raise TaskResultContextError(
                        "Operator-recovered task step does not match exactly one recovery journal event; no model request should be sent."
                    )
        # A successful status field alone is not sufficient provenance.
        # Require the owner-scoped latest journal event to bind this exact result.
        event_getter = getattr(self._task_store, "get_completion_event_for_owner", None)
        if not callable(event_getter):
            raise TaskResultContextError(
                "Task store cannot prove completion-event provenance; no model request should be sent."
            )
        try:
            completion_event = event_getter(
                task_id, owner_id=owner_id, session_id=session_id,
            )
        except Exception as exc:
            raise TaskResultContextError(
                "Task completion journal could not be safely resolved; no model request should be sent."
            ) from exc
        canonical_result = json.dumps(
            result_payload, ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False,
        )
        expected_result_digest = hashlib.sha256(canonical_result.encode("utf-8")).hexdigest()
        if (
            not isinstance(completion_event, Mapping)
            or completion_event.get("task_id") != task_id
            or completion_event.get("event") != "succeeded"
            or type(completion_event.get("sequence")) is not int
            or completion_event.get("sequence") < 1
            or not isinstance(completion_event.get("details"), Mapping)
            or completion_event["details"].get("result_sha256") != expected_result_digest
        ):
            raise TaskResultContextError(
                "Selected task result does not match its owner-scoped completion journal; no model request should be sent."
            )
        event_at = completion_event.get("at")
        if not isinstance(event_at, str) or not event_at.strip() or len(event_at) > 64:
            raise TaskResultContextError("Task completion journal timestamp is invalid.")
        try:
            parsed_event_at = datetime.fromisoformat(event_at.replace("Z", "+00:00"))
            if parsed_event_at.tzinfo is None or parsed_event_at.utcoffset() is None:
                raise ValueError("timezone required")
            parsed_event_at = parsed_event_at.astimezone(timezone.utc)
        except (TypeError, ValueError, OverflowError) as exc:
            raise TaskResultContextError("Task completion journal timestamp is invalid.") from exc
        if parsed_event_at < parsed_lifecycle["created_at"]:
            raise TaskResultContextError("Task completion journal predates task creation.")
        # The terminal task update and succeeded event are committed in one
        # transaction. Their timestamps must therefore identify the same
        # instant; accepting a mismatch would create contradictory lifecycle
        # provenance for downstream grounding and semantic verification.
        if parsed_event_at != parsed_lifecycle["completed_at"]:
            raise TaskResultContextError(
                "Task completion journal timestamp does not match the terminal task timestamp."
            )
        lifecycle["completion_event"] = {
            "sequence": completion_event["sequence"],
            "at": event_at,
            "result_sha256": expected_result_digest,
        }
        step_results = {"task_result": result_payload}
        raw_claims = []
        provider_claims = []
        if isinstance(result_payload, Mapping) and "evidence_claims" in result_payload:
            raw_claims = result_payload["evidence_claims"]
            try:
                # Validate the task-authored schema before attaching lifecycle
                # provenance owned by the trusted task-result provider.
                normalize_source_claims("task_result", raw_claims)
                provider_claims = [
                    {
                        "claim_key": claim["claim_key"],
                        "claim_value": claim["claim_value"],
                        "text": claim["text"],
                        "source_record_id": task_id,
                        "temporal_evidence": lifecycle["temporal_evidence"],
                    }
                    for claim in raw_claims
                ]
                claims = normalize_source_claims("task_result", provider_claims)
            except (TypeError, ValueError) as exc:
                raise TaskResultContextError(
                    "Selected task returned malformed structured evidence claims; no model request should be sent."
                ) from exc
            step_results["structured_evidence_claims"] = claims
        try:
            rendered_text = build_task_result_context(
                task_id, step_results, max_chars=max_chars,
                lifecycle_metadata=lifecycle,
            )
            if rendered_text is None:
                return None
            return ContextProviderResult(
                source="task_result",
                rendered_text=rendered_text,
                claims=provider_claims,
                metadata={"task_id": task_id, "temporal_evidence": lifecycle["temporal_evidence"]},
            )
        except (TypeError, ValueError) as exc:
            raise TaskResultContextError(
                "Selected task result could not be safely prepared; no model request should be sent."
            ) from exc


__all__ = ["TaskResultContextError", "TaskResultContextProvider"]
