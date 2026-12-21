"""Deterministic, advisory skill routing over a versioned data-only route map.

Routing never invokes a skill. The caller remains responsible for authorization,
availability checks, and any explicit approval required by the selected skill.
"""
from __future__ import annotations

from pathlib import Path
import json
import re
from typing import Any, Iterable

_MAX_ROUTE_BYTES = 64 * 1024
_MAX_TASK_CHARS = 4_000
_MAX_ROUTES = 64
_MAX_KEYWORDS = 32
_MAX_SKILLS = 16


def _reject_constant(_value: str):
    raise ValueError("route_config_non_finite_number")


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("route_config_duplicate_key")
        result[key] = value
    return result


def _normalize(value: str) -> str:
    return re.sub(r"\s+", " ", value.casefold()).strip()


class SkillRouter:
    """Load a bounded route map and return deterministic advisory suggestions."""

    def __init__(self, route_file: str | Path | None = None):
        self.route_file = Path(route_file) if route_file is not None else Path(__file__).with_name("routes.json")
        try:
            raw = self.route_file.read_bytes()
        except OSError as exc:
            raise ValueError("route_config_unavailable") from exc
        if len(raw) > _MAX_ROUTE_BYTES:
            raise ValueError("route_config_too_large")
        try:
            payload = json.loads(
                raw.decode("utf-8"),
                object_pairs_hook=_unique_object,
                parse_constant=_reject_constant,
            )
        except (UnicodeError, json.JSONDecodeError, ValueError) as exc:
            raise ValueError("route_config_invalid") from exc
        self._routes = self._validate(payload)

    @staticmethod
    def _validate(payload: Any) -> tuple[dict[str, Any], ...]:
        if not isinstance(payload, dict) or set(payload) != {"schema_version", "routes"}:
            raise ValueError("route_config_schema_invalid")
        if type(payload["schema_version"]) is not int or payload["schema_version"] != 1:
            raise ValueError("route_config_version_unsupported")
        routes = payload["routes"]
        if not isinstance(routes, list) or not 1 <= len(routes) <= _MAX_ROUTES:
            raise ValueError("route_config_routes_invalid")
        validated = []
        seen = set()
        for item in routes:
            if not isinstance(item, dict) or set(item) != {"id", "label", "priority", "keywords", "skills"}:
                raise ValueError("route_config_entry_invalid")
            route_id, label, priority = item["id"], item["label"], item["priority"]
            if (not isinstance(route_id, str) or not re.fullmatch(r"[a-z][a-z0-9_-]{1,47}", route_id)
                    or route_id in seen):
                raise ValueError("route_config_id_invalid")
            if not isinstance(label, str) or not 1 <= len(label) <= 80:
                raise ValueError("route_config_label_invalid")
            if type(priority) is not int or not 0 <= priority <= 100:
                raise ValueError("route_config_priority_invalid")
            keywords, skills = item["keywords"], item["skills"]
            if (not isinstance(keywords, list) or not 1 <= len(keywords) <= _MAX_KEYWORDS
                    or any(not isinstance(v, str) or not 1 <= len(v.strip()) <= 80 for v in keywords)):
                raise ValueError("route_config_keywords_invalid")
            if (not isinstance(skills, list) or not 1 <= len(skills) <= _MAX_SKILLS
                    or any(not isinstance(v, str) or not re.fullmatch(r"[a-z][a-z0-9_-]{1,63}", v) for v in skills)
                    or len(set(skills)) != len(skills)):
                raise ValueError("route_config_skills_invalid")
            seen.add(route_id)
            validated.append({
                "id": route_id, "label": label, "priority": priority,
                "keywords": tuple(_normalize(v) for v in keywords),
                "skills": tuple(skills),
            })
        return tuple(validated)

    def recommend(
        self,
        task: str,
        *,
        available_skills: Iterable[str] | None = None,
        limit: int = 3,
    ) -> tuple[dict[str, Any], ...]:
        if not isinstance(task, str) or not task.strip() or len(task) > _MAX_TASK_CHARS:
            raise ValueError("task_must_be_nonempty_text_within_limit")
        if type(limit) is not int or not 1 <= limit <= 10:
            raise ValueError("limit_out_of_range")
        available = None
        if available_skills is not None:
            if isinstance(available_skills, (str, bytes)):
                raise ValueError("available_skill_names_invalid")
            try:
                iterator = iter(available_skills)
            except TypeError as exc:
                raise ValueError("available_skill_names_invalid") from exc
            names = []
            while True:
                try:
                    name = next(iterator)
                except StopIteration:
                    break
                except Exception as exc:
                    raise ValueError("available_skill_names_invalid") from exc
                if len(names) >= 256:
                    raise ValueError("available_skill_names_too_large")
                if (
                    not isinstance(name, str)
                    or not re.fullmatch(r"[a-z][a-z0-9_-]{1,63}", name)
                ):
                    raise ValueError("available_skill_names_invalid")
                names.append(name)
            available = frozenset(names)
        normalized = _normalize(task)
        matches = []
        for route in self._routes:
            matched = tuple(
                keyword for keyword in route["keywords"]
                if keyword in normalized
            )
            if not matched:
                continue
            skills = tuple(
                name for name in route["skills"]
                if available is None or name in available
            )
            if not skills:
                continue
            matches.append({
                "route_id": route["id"],
                "label": route["label"],
                "score": len(matched),
                "priority": route["priority"],
                "matched_keywords": matched,
                "skills": skills,
            })
        matches.sort(
            key=lambda item: (-item["score"], -item["priority"], item["route_id"])
        )
        return tuple(matches[:limit])
